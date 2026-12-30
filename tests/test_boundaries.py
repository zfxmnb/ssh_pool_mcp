"""Boundary tests for queueing, revocation, limits and cancellation cleanup."""

import asyncio
import base64
import json
import os
import tempfile
import unittest
from asyncio.subprocess import Process
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from agents import detected, parse_agents
from broker import Broker
from common import LEGACY_TARGETS, TARGETS, Inventory, Limits, Request, Target
from connection import OUTPUT_LIMIT, Connection, read_output
from init_project import setup
from pool import HostPool


def request(project: Path, session: str = "one") -> Request:
    """Build a simple local request for the given project and session."""
    return Request(
        project=str(project),
        session_id=session,
        target=Target(ip="192.0.2.10", user="agent"),
        command="pwd",
        cwd=None,
        timeout_s=1,
    )


def reader_for(req: Request) -> asyncio.StreamReader:
    """Create a stream preloaded with one serialized request line."""
    reader = asyncio.StreamReader()
    reader.feed_data(req.model_dump_json().encode() + b"\n")
    return reader


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    """Verify fail-closed behavior at queue, limit and lifecycle boundaries."""

    def setUp(self) -> None:
        """Create an isolated project inventory and single-slot pool per test."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.req = request(self.root)
        self.pool = HostPool(Limits(max_per_ip=1, idle_s=5, queue_s=1, max_waiting=1))
        self.path = self.root / TARGETS
        self.path.parent.mkdir()
        self.path.write_text('[[targets]]\nip="192.0.2.10"\nuser="agent"\n')

    async def test_full_queue_rejects_then_recovers(self) -> None:
        """A full per-IP queue rejects new requests and recovers after release."""
        await self.pool.acquire(self.req)
        queued = asyncio.create_task(self.pool.acquire(request(self.root, "two")))
        await asyncio.sleep(0)
        try:
            with self.assertRaisesRegex(RuntimeError, "queue for this IP is full"):
                await self.pool.acquire(request(self.root, "three"))
            self.assertEqual(len(self.pool.waiting), 1)
        finally:
            queued.cancel()
            await asyncio.gather(queued, return_exceptions=True)
        self.assertFalse(self.pool.waiting)
        self.assertTrue(self.pool.connections[0].busy)

    async def test_failed_connection_releases_capacity(self) -> None:
        """A connect failure must not leak per-IP capacity accounting."""
        with patch.object(
            Connection, "connect", side_effect=ConnectionError("offline")
        ):
            with self.assertRaisesRegex(ConnectionError, "offline"):
                await self.pool.run(self.req)
        self.assertFalse(self.pool.connections)
        _, reused = await self.pool.acquire(request(self.root, "next"))
        self.assertFalse(reused)

    async def test_connect_timeout_never_starts_command(self) -> None:
        """Timing out during connect reports connect_timeout without executing."""
        with patch.object(
            Connection, "connect", side_effect=TimeoutError
        ), patch.object(Connection, "execute") as execute:
            result = await self.pool.run(self.req)
            self.assertEqual(result["status"], "connect_timeout")
            execute.assert_not_awaited()
        self.assertFalse(self.pool.connections)

    async def test_disconnect_cancels_queued_request(self) -> None:
        """Closing the client pipe cancels a request still waiting in the queue."""
        broker = Broker()
        broker.pools[self.req.target.ip] = self.pool
        first, _ = await self.pool.acquire(self.req)
        reader = reader_for(request(self.root, "two"))
        task = asyncio.create_task(broker.dispatch(reader))
        async with asyncio.timeout(2):
            while not self.pool.waiting:
                await asyncio.sleep(0)
            reader.feed_eof()
            with self.assertRaises(ConnectionAbortedError):
                await task
        self.assertFalse(self.pool.waiting)
        self.assertEqual(self.pool.connections, [first])

    async def test_rejects_removed_target_before_queueing(self) -> None:
        """Inventory edits invalidate requests before they reach a pool."""
        self.path.write_text('[[targets]]\nip="192.0.2.11"\nuser="agent"\n')
        broker = Broker()
        with self.assertRaisesRegex(ValueError, "target changed"):
            await broker.dispatch(reader_for(self.req))
        self.assertFalse(broker.pools)

    async def test_inventory_rejects_fifo_and_symlink(self) -> None:
        """Non-regular inventory files and symlinks are rejected safely."""
        self.path.unlink()
        # A FIFO would block normal reads; O_NONBLOCK plus regular-file checks reject it.
        os.mkfifo(self.path)
        with self.assertRaises(ValueError):
            await Inventory.read(self.root)
        self.path.unlink()
        self.path.symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            await Inventory.read(self.root)

    async def test_revoke_during_connect(self) -> None:
        """Removing the target while connecting prevents command execution."""
        async def revoke() -> None:
            self.path.write_text('[[targets]]\nip="192.0.2.11"\nuser="agent"\n')

        with patch.object(Connection, "connect", side_effect=revoke), patch.object(
            Connection, "execute"
        ) as execute:
            with self.assertRaisesRegex(ValueError, "target changed"):
                await self.pool.run(self.req)
            execute.assert_not_awaited()
        self.assertFalse(self.pool.connections)

    async def test_global_limit_and_release_across_hosts(self) -> None:
        """The global connection cap is shared and released across host pools."""
        shared: set[Connection] = set()
        limits = self.pool.limits.model_copy(update={"max_connections": 1})
        left, right = HostPool(limits, shared), HostPool(limits, shared)
        a, _ = await left.acquire(self.req)
        other = self.req.model_copy(
            update={"target": Target(ip="192.0.2.11", user="agent")}
        )
        with self.assertRaisesRegex(RuntimeError, "Global SSH connection limit reached"):
            await right.acquire(other)
        await left.release(a, False)
        b, _ = await right.acquire(other)
        self.assertEqual(shared, {b})
        await right.release(b, False)
        self.assertFalse(shared)

    async def test_handler_limit_rejects_before_dispatch(self) -> None:
        """The global handler cap rejects connections before parsing requests."""
        broker = Broker()
        broker.limits = broker.limits.model_copy(update={"max_requests": 1})
        # Occupy the single handler slot with a dummy task.
        active = asyncio.create_task(asyncio.sleep(0))
        broker.handlers.add(active)
        writer = Mock(spec=asyncio.StreamWriter)
        await broker.handle(reader_for(self.req), writer)
        self.assertIn("Global request limit reached", json.loads(writer.write.call_args.args[0])["error"])
        self.assertFalse(broker.pools)
        writer.close.assert_called_once()
        await active

    def test_normalized_address_must_be_unambiguous(self) -> None:
        """IPv4-mapped IPv6 normalizes to IPv4 and ambiguity requires filters."""
        second = Target(ip="::ffff:192.0.2.10", user="deploy", port=2222)
        inventory = Inventory(targets=[self.req.target, second])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            inventory.select(self.req.target.ip, None, None)
        self.assertEqual(inventory.select("::ffff:192.0.2.10", None, 2222), second)

    async def test_output_limit_drain_and_truncation(self) -> None:
        """Output beyond the cap is dropped but drained and flagged as truncated."""
        for extra in (0, 1, OUTPUT_LIMIT):
            with self.subTest(extra=extra):
                stream = asyncio.StreamReader()
                stream.feed_data(b"x" * (OUTPUT_LIMIT + extra))
                stream.feed_eof()
                output, truncated = await read_output(stream)
                self.assertEqual(len(output), OUTPUT_LIMIT)
                self.assertEqual(truncated, extra > 0)
                # The stream must be fully drained so the child cannot block.
                self.assertTrue(stream.at_eof())

    def test_detected_antigravity_preserves_other_servers(self) -> None:
        """Detecting Antigravity merges config without clobbering other servers."""
        config = self.root / ".agents/mcp_config.json"
        config.parent.mkdir()
        config.write_text('{"mcpServers":{"existing":{"command":"keep"}}}')
        with patch(
            "shutil.which", side_effect=lambda cmd: "/bin/agy" if cmd == "agy" else None
        ):
            clients = detected()
        self.assertEqual(clients, ["antigravity"])
        setup(self.root, None, clients)
        servers = json.loads(config.read_text())["mcpServers"]
        self.assertEqual(servers["existing"]["command"], "keep")
        self.assertEqual(servers["ssh_pool"]["args"][-1], str(self.root))
        self.assertFalse((self.root / ".gemini/settings.json").exists())

    def test_failed_upgrade_keeps_original_layout(self) -> None:
        """A failed multi-file upgrade rolls back files and new directories."""
        legacy = self.root / LEGACY_TARGETS
        legacy.parent.mkdir()
        self.path.rename(legacy)
        # A regular file where a config directory is expected forces the failure.
        (self.root / ".cursor").write_text("existing file")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with self.assertRaises((ValueError, OSError)):
            setup(self.root, None, parse_agents("codex,cursor"))
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    async def test_timeout_includes_pipe_drain_after_exit(self) -> None:
        """Command timeout still bounds waiting for pipes held open after exit."""
        proc = Mock(spec=Process, returncode=0)
        proc.wait = AsyncMock(return_value=0)
        proc.stdout = asyncio.StreamReader()
        proc.stderr = asyncio.StreamReader()
        proc.stderr.feed_eof()
        # Simulate an exited child while another process holds the pipe open.
        with patch("asyncio.create_subprocess_exec", return_value=proc):
            task = asyncio.create_task(Connection(self.req).execute(self.req))
            try:
                done, _ = await asyncio.wait({task}, timeout=self.req.timeout_s + 0.3)
            finally:
                proc.stdout.feed_eof()
                await asyncio.gather(task, return_exceptions=True)
            self.assertIn(task, done, "Command still awaits pipe EOF after timeout")
            self.assertIsInstance(task.exception(), TimeoutError)

    async def test_revocation_while_queued_blocks_dispatch(self) -> None:
        """Revoking the inventory while queued prevents connection and execution."""
        broker = Broker()
        broker.pools[self.req.target.ip] = self.pool
        first, _ = await self.pool.acquire(self.req)
        reader = reader_for(request(self.root, "waiting"))
        with patch.object(
            Connection, "connect", side_effect=ConnectionError("offline")
        ) as connect:
            task = asyncio.create_task(broker.dispatch(reader))
            async with asyncio.timeout(2):
                while not self.pool.waiting:
                    await asyncio.sleep(0)
                # Remove the target and free the slot so the queued request revalidates.
                self.path.write_text('[[targets]]\nip="192.0.2.11"\nuser="agent"\n')
                async with self.pool.changed:
                    first.busy = False
                    self.pool.changed.notify_all()
                with self.assertRaisesRegex(ValueError, "target changed"):
                    await task
            connect.assert_not_awaited()
            self.assertFalse(self.pool.connections)

    async def test_cancel_during_release_does_not_strand_busy_slot(self) -> None:
        """Cancellation while cleanup holds the lock must still release capacity."""
        conn, _ = await self.pool.acquire(self.req)
        conn.busy = False
        conn.master = Mock(spec=Process, pid=1, returncode=0, stdin=None)
        started = asyncio.Event()
        finish = asyncio.Event()

        async def execute(req: Request) -> dict[str, object]:
            started.set()
            await finish.wait()
            return {"status": "completed"}

        with patch.object(conn, "alive", return_value=True), patch.object(
            conn, "execute", execute
        ):
            task = asyncio.create_task(self.pool.run(self.req))
            async with asyncio.timeout(2):
                await started.wait()
                # Simulate a cleanup task holding the pool lock.
                async with self.pool.changed:
                    finish.set()
                    await asyncio.sleep(0)
                    task.cancel()
                    await asyncio.sleep(0)
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await self.pool.reap(shutdown=True)
            self.assertFalse(self.pool.connections, "Cancellation left a busy slot that cannot be reclaimed")

    async def test_lock_wait_counts_toward_queue_deadline(self) -> None:
        """Time spent waiting for the pool lock counts against queue_s."""
        entered = asyncio.Event()

        async def acquire() -> None:
            entered.set()
            await self.pool.acquire(self.req)

        # Hold the lock longer than queue_s; the waiting acquire must time out.
        async with self.pool.changed:
            task = asyncio.create_task(acquire())
            await entered.wait()
            await asyncio.sleep(self.pool.limits.queue_s + 0.1)
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(task, 2)

    @staticmethod
    def decode_powershell(command: str) -> str:
        """Decode the Base64-encoded script embedded in a PowerShell command line."""
        return base64.b64decode(command.rsplit(" ", 1)[1]).decode("utf-16le")

    async def test_detect_shell_records_powershell_and_uses_ps_style(self) -> None:
        """Shell probing records PowerShell and subsequent commands use PowerShell."""
        conn = Connection(self.req)

        async def fake(remote_command: str, timeout_s: float):
            if "$PSVersionTable" in remote_command:
                return (
                    0,
                    "SSH_POOL_SHELL:powershell\n"
                    "SSH_POOL_SHELL_PATH:C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\n",
                    False,
                    "",
                    False,
                )
            return 1, "", False, "not found", False

        with patch.object(conn, "_client", fake):
            await conn.detect_shell()
        self.assertEqual(conn.shell, "powershell")
        self.assertEqual(conn.shell_program, "powershell.exe")
        command = conn._powershell_command("Get-Item missing", "~/app")
        self.assertIn("powershell.exe", command)
        self.assertIn("-EncodedCommand", command)
        script = self.decode_powershell(command)
        self.assertIn("$__ssh_pool_ok = $?", script)
        self.assertIn("if (-not $__ssh_pool_ok) { exit 1 }", script)

    async def test_detect_shell_records_cmd_and_builds_cmd_style(self) -> None:
        """Shell probing records cmd with COMSPEC and builds cmd command prefixes."""

        async def fake(remote_command: str, timeout_s: float):
            if "%COMSPEC%" in remote_command:
                return (
                    0,
                    "SSH_POOL_SHELL:cmd\n"
                    "SSH_POOL_SHELL_PATH:C:\\Windows\\system32\\cmd.exe\n",
                    False,
                    "",
                    False,
                )
            return 1, "", False, "not found", False

        conn = Connection(self.req)
        with patch.object(conn, "_client", fake):
            await conn.detect_shell()
        self.assertEqual(conn.shell, "cmd")
        self.assertEqual(conn.shell_path, "C:\\Windows\\system32\\cmd.exe")
        self.assertEqual(
            conn._cmd_command("dir", "~/app"),
            'cd /d "%USERPROFILE%\\app" || exit 125 & dir',
        )
        self.assertEqual(conn._cmd_command("dir", None), "dir")

    async def test_detect_shell_continues_after_probe_timeout(self) -> None:
        """A timed-out probe skips only that shell and tries the remaining probes."""

        async def fake(remote_command: str, timeout_s: float):
            if "SSH_POOL_SHELL:posix" in remote_command:
                raise TimeoutError
            if "$PSVersionTable" in remote_command:
                return (
                    0,
                    "SSH_POOL_SHELL:powershell\n"
                    "SSH_POOL_SHELL_PATH:C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\n",
                    False,
                    "",
                    False,
                )
            return 1, "", False, "not found", False

        conn = Connection(self.req)
        with patch.object(conn, "_client", fake):
            await conn.detect_shell()
        self.assertEqual(conn.shell, "powershell")

    async def test_detect_shell_fallback_is_unknown_and_runs_posix(self) -> None:
        """Failed detection records unknown and execution falls back to POSIX sh."""

        async def fake(remote_command: str, timeout_s: float):
            return 1, "", False, "not found", False

        conn = Connection(self.req)
        with patch.object(conn, "_client", fake):
            await conn.detect_shell()
        self.assertEqual(conn.shell, "unknown")
        self.assertIsNone(conn.shell_path)

        async def capture(remote_command: str, timeout_s: float):
            capture.remote_command = remote_command
            return 0, "ok", False, "", False

        with patch.object(conn, "_client", capture):
            result = await conn.execute(self.req)
        self.assertEqual(result["shell"], "unknown")
        self.assertTrue(capture.remote_command.startswith("sh -c "))

    async def test_detect_shell_rejects_posix_false_cmd_match(self) -> None:
        """A cmd marker without a Windows drive path is ignored."""

        async def fake(remote_command: str, timeout_s: float):
            if "%COMSPEC%" in remote_command:
                return 0, "SSH_POOL_SHELL:cmd\nSSH_POOL_SHELL_PATH:%COMSPEC%\n", False, "", False
            return 1, "", False, "not found", False

        conn = Connection(self.req)
        with patch.object(conn, "_client", fake):
            await conn.detect_shell()
        self.assertEqual(conn.shell, "unknown")

    async def test_interrupted_ssh_client_has_unknown_result(self) -> None:
        """Signal-terminated SSH clients report unknown and discard the connection."""
        proc = Mock(spec=Process, returncode=-15)
        proc.wait = AsyncMock(return_value=-15)
        proc.stdout = asyncio.StreamReader()
        proc.stderr = asyncio.StreamReader()
        proc.stdout.feed_eof()
        proc.stderr.feed_eof()
        with patch("asyncio.create_subprocess_exec", return_value=proc):
            result = await Connection(self.req).execute(self.req)
        self.assertEqual(result["status"], "unknown", result)
