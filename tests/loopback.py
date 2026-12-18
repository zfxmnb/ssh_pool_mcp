"""End-to-end loopback test using real OpenSSH and three MCP client processes."""

import asyncio
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
from contextlib import AsyncExitStack
from pathlib import Path

import asyncssh
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ElicitRequestParams, ElicitResult, Implementation

# Source directory copied into a temporary runtime for each test run.
SOURCE = Path(__file__).resolve().parents[1]
# Loopback SSH server always listens on localhost.
IP = "127.0.0.1"
# Commands received by the fake SSH server, used to assert execution counts.
events: list[str] = []


class TestServer(asyncssh.SSHServer):
    """Authenticate using the ephemeral client key for this test run."""

    client_key: asyncssh.SSHKey

    def begin_auth(self, username: str) -> bool:
        """Require authentication for every connection."""
        return True

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return key == self.client_key


async def respond(process: asyncssh.SSHServerProcess[str]) -> None:
    """Return deterministic test data without executing client-supplied commands."""
    # Return test data without executing client-supplied commands.
    cmd = process.command or ""
    events.append(cmd)
    if "drop_test" in cmd:
        # Abort mid-command to simulate a dropped SSH connection.
        process.channel.get_connection().abort()
        return
    if "wait_test" in cmd:
        # Hold the command open so tests can queue or cancel around it.
        await asyncio.sleep(1.5)
    if "large_test" in cmd:
        # Emit more than the 64 KiB cap on both streams to test truncation.
        process.stdout.write("x" * 120000)
        process.stderr.write("y" * 120000)
    else:
        process.stdout.write(cmd)
        process.stderr.write("test stderr")
    process.exit(7 if "exit_test" in cmd else 0)


async def client(
    stack: AsyncExitStack, root: Path, project: Path, port: int, name: str = "codex"
) -> ClientSession:
    """Initialize a project and return an initialized MCP client session.

    Args:
        stack: AsyncExitStack that owns the client transport lifetime.
        root: Temporary runtime directory containing copied sources.
        project: Project directory to initialize (created if missing).
        port: Loopback SSH port.
        name: MCP client name used for session scoping.
    """
    if not project.exists():
        project.mkdir()
        (project / "AGENTS.md").write_text("# existing\n")
    # Run initialization twice to verify generated guides/config stay idempotent.
    for _ in range(2):
        subprocess.run(
            [
                sys.executable,
                str(root / "init_project.py"),
                str(project),
                "--ip",
                IP,
                "--port",
                str(port),
                "--user",
                "tester",
                "--cwd",
                "/tmp/demo app",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    assert (project / "AGENTS.md").read_text().count("## SSH") == 1
    config = tomllib.loads((project / ".codex/config.toml").read_text())
    settings = config["mcp_servers"]["ssh_pool"]
    params = StdioServerParameters(command=settings["command"], args=settings["args"])
    streams = await stack.enter_async_context(stdio_client(params))
    session = await stack.enter_async_context(
        ClientSession(*streams, client_info=Implementation(name=name, version="test"))
    )
    await session.initialize()
    listed = await session.call_tool(
        "list_targets", {}, meta={"threadId": "thread-abc"}
    )
    assert (
        listed.structuredContent
        and listed.structuredContent["session_id"] == "thread-abc"
    )
    assert len(listed.structuredContent["targets"]) == 1
    return session


async def run(
    session: ClientSession, key: str, cmd: str, timeout: int = 5
) -> dict[str, object]:
    """Call ssh_exec and assert the tool returned a non-error structured result."""
    response = await session.call_tool(
        "ssh_exec", {"ip": IP, "command": cmd, "session_id": key, "timeout_s": timeout}
    )
    assert not response.isError and response.structuredContent, response.content
    return response.structuredContent


async def temporary_client(root: Path, port: int) -> None:
    """Test temporary authorization flow: approval, reuse, revocation and no files."""
    project = root / "unconfigured"
    project.mkdir()
    allow = False

    async def approve(context: object, params: ElicitRequestParams) -> ElicitResult:
        """Simulate the user accepting or declining the MCP elicitation form."""
        assert IP in params.message and str(port) in params.message
        if not allow:
            return ElicitResult(action="decline")
        return ElicitResult(action="accept", content={"allow": True})

    params = StdioServerParameters(
        command=sys.executable, args=[str(root / "server.py")], cwd=project
    )
    async with stdio_client(params) as streams, ClientSession(
        *streams, elicitation_callback=approve
    ) as client:
        await client.initialize()
        before = len(events)
        tools = await client.list_tools()
        # Temporary setup is exposed only when the server is not in strict mode.
        assert "prepare_ssh" in {t.name for t in tools.tools}
        info = await client.call_tool("list_targets", {})
        assert (
            info.structuredContent
            and info.structuredContent["next_tool"] == "prepare_ssh"
        )
        meta = {"threadId": "thread-A"}
        missing = await client.call_tool("prepare_ssh", {}, meta=meta)
        assert (
            missing.structuredContent
            and missing.structuredContent["status"] == "needs_input"
        )
        target = {"ip": IP, "user": "tester", "port": port}
        result = await client.call_tool("prepare_ssh", target, meta=meta)
        assert (
            result.structuredContent
            and result.structuredContent["status"] == "cancelled"
        ), result
        allow = True
        result = await client.call_tool("prepare_ssh", target, meta=meta)
        assert (
            result.structuredContent and result.structuredContent["status"] == "ready"
        ), result
        sid = result.structuredContent["session_id"]
        args = {"ip": IP, "session_id": sid, "command": "test_temp"}
        # Temporary sessions are bound to the chat thread and target parameters.
        assert (
            await client.call_tool("ssh_exec", args, meta={"threadId": "other"})
        ).isError
        assert (
            await client.call_tool("ssh_exec", {**args, "user": "other"}, meta=meta)
        ).isError
        assert len(events) == before
        # First execution creates the connection; second reuses the master.
        for reused in (False, True):
            result = await client.call_tool("ssh_exec", args, meta=meta)
            assert (
                result.structuredContent
                and result.structuredContent["reused"] == reused
            ), result
            # Temporary tokens must never be exposed to the client.
            assert "token" not in result.structuredContent
        closed = await client.call_tool("close_session", {"session_id": sid}, meta=meta)
        assert not closed.isError, closed
        assert (await client.call_tool("ssh_exec", args, meta=meta)).isError
        assert len(events) == before + 2
        # Temporary sessions must not create project files.
        assert not list(project.iterdir())
        inventory = project / ".ssh-pool" / "targets.toml"
        inventory.parent.mkdir()
        inventory.touch()
        blocked = await client.call_tool("prepare_ssh", target, meta=meta)
        assert blocked.isError and "reloading" in str(blocked.content)
        print(
            "PASS temporary guidance, approval, thread isolation, reuse, revocation and no files"
        )


async def saved_client(root: Path, port: int) -> None:
    """Test save_target confirmation, temporary conversion, shared scope and strict mode."""
    a, b = root / "save-a", root / "save-b"
    a.mkdir()
    b.mkdir()
    shared = root / "home/.ssh-pool/shared.toml"
    local = a / ".ssh-pool/targets.toml"
    target = {"ip": IP, "user": "tester", "port": port, "cwd": "/tmp/demo app"}
    allow = False
    prompts: list[str] = []

    async def approve(context: object, params: ElicitRequestParams) -> ElicitResult:
        """Record confirmation messages and return the current allow flag."""
        prompts.append(params.message)
        return ElicitResult(action="accept", content={"allow": allow})

    def params(project: Path, strict: bool = False) -> StdioServerParameters:
        """Build server parameters for workspace mode or strict --project mode."""
        args = [
            str(root / "server.py"),
            "--project" if strict else "--workspace",
            str(project),
        ]
        return StdioServerParameters(
            command=sys.executable,
            args=args,
            cwd=root,
            env={"HOME": str(root / "home")},
        )

    before = len(events)
    meta = {"threadId": "save-chat"}
    async with stdio_client(params(a)) as streams, ClientSession(
        *streams, elicitation_callback=approve
    ) as session:
        await session.initialize()
        assert "save_target" in {t.name for t in (await session.list_tools()).tools}
        rejected = await session.call_tool("save_target", target)
        assert (
            rejected.structuredContent
            and rejected.structuredContent["status"] == "cancelled"
        )
        # Declining confirmation must not create any inventory.
        assert not local.exists() and not shared.exists()
        allow = True
        temp = await session.call_tool("prepare_ssh", target, meta=meta)
        assert temp.structuredContent
        sid = temp.structuredContent["session_id"]
        transfer = {"session_id": sid}
        # Converting a temporary session is bound to its original chat thread.
        assert (
            await session.call_tool("save_target", transfer, meta={"threadId": "other"})
        ).isError
        # Mixing session_id with target parameters is rejected.
        assert (
            await session.call_tool("save_target", {**transfer, "ip": IP}, meta=meta)
        ).isError
        assert len(prompts) == 2
        allow = False
        rejected = await session.call_tool("save_target", transfer, meta=meta)
        assert (
            rejected.structuredContent
            and rejected.structuredContent["status"] == "cancelled"
        )
        assert not local.exists()
        allow = True
        saved = await session.call_tool("save_target", transfer, meta=meta)
        assert (
            saved.structuredContent and saved.structuredContent["status"] == "saved"
        ), saved
        # Prompt must mention the destination path and persistence semantics.
        assert str(local) in prompts[-1] and "persistently" in prompts[-1]
        assert saved.structuredContent["scope"] == "project"
        assert (
            local.is_file() and not shared.exists() and not (a / "AGENTS.md").exists()
        )
        # Saving only writes connection parameters, never tokens, and never connects.
        assert "token" not in local.read_text() and len(events) == before
        info = await session.call_tool("list_targets", {})
        assert info.structuredContent and info.structuredContent["targets"] == [target]
        assert (
            await run(session, saved.structuredContent["session_id"], "saved_target")
        )["exit_code"] == 0
        repeat = await session.call_tool("save_target", target)
        assert (
            repeat.structuredContent
            and repeat.structuredContent["status"] == "unchanged"
        )
        assert (
            await session.call_tool("save_target", {**target, "cwd": "/changed"})
        ).isError
        # The previous temporary authorization becomes invalid after saving.
        assert (
            await session.call_tool(
                "ssh_exec", {"session_id": sid, "ip": IP, "command": "stale"}, meta=meta
            )
        ).isError
    async with stdio_client(params(a)) as streams, ClientSession(
        *streams, elicitation_callback=approve
    ) as session:
        await session.initialize()
        listed = await session.call_tool("list_targets", {})
        assert listed.structuredContent and listed.structuredContent["targets"] == [
            target
        ]
        # Explicit global scope saves into the shared inventory with 0600 permissions.
        result = await session.call_tool("save_target", {**target, "scope": "global"})
        assert (
            result.structuredContent and result.structuredContent["status"] == "saved"
        ), result
        assert "global" in prompts[-1] and str(shared) in prompts[-1]
        assert shared.stat().st_mode & 0o777 == 0o600
    async with stdio_client(params(b)) as streams, ClientSession(*streams) as session:
        await session.initialize()
        listed = await session.call_tool("list_targets", {})
        assert listed.structuredContent and listed.structuredContent["targets"] == []
        listed = await session.call_tool("list_targets", {"scope": "global"})
        assert listed.structuredContent and listed.structuredContent["targets"] == [
            target
        ]
        args = {
            "session_id": listed.structuredContent["session_id"],
            "ip": IP,
            "command": "shared_target",
        }
        # Default project scope does not fall back to shared targets.
        blocked = await session.call_tool("ssh_exec", args)
        assert (
            blocked.structuredContent
            and blocked.structuredContent["status"] == "needs_input"
        )
        assert len(events) == before + 1
        ok = await session.call_tool("ssh_exec", {**args, "scope": "global"})
        assert ok.structuredContent and ok.structuredContent["exit_code"] == 0, ok
        shared.unlink()
        assert (
            await session.call_tool("ssh_exec", {**args, "scope": "global"})
        ).isError
        assert not list(b.iterdir())
    async with stdio_client(params(a, True)) as streams, ClientSession(
        *streams
    ) as session:
        await session.initialize()
        # Strict --project mode rejects any shared-scope operation.
        assert (await session.call_tool("list_targets", {"scope": "global"})).isError
        assert (
            await session.call_tool("save_target", {**target, "scope": "global"})
        ).isError
    assert len(events) == before + 2
    print(
        "PASS save confirmation, temporary conversion, immediate use, restart, shared targets and strict project isolation"
    )


async def check(root: Path, port: int, runtime: Path) -> None:
    """Exercise pooling, reuse, limits, failures and broker crash recovery."""
    async with AsyncExitStack() as stack:
        a = await client(stack, root, root / "one", port)
        b = await client(stack, root, root / "two", port)
        c = await client(stack, root, root / "one", port, "claude")
        # Strict initialized projects do not expose prepare_ssh.
        assert "prepare_ssh" not in {t.name for t in (await a.list_tools()).tools}
        ref = {"session_id": "cold"}
        states = await asyncio.gather(
            *(s.call_tool("session_status", ref) for s in (a, b, c))
        )
        assert all(
            s.structuredContent and s.structuredContent["busy"] == 0 for s in states
        )
        # All three concurrent clients share exactly one broker startup.
        assert (root / "starts").read_text().splitlines() == ["start"]
        # Non-ASCII and special characters exercise the stable session ID digest.
        meta = {"threadId": "café / " + "x" * 256}
        ids = [await a.call_tool("list_targets", {}, meta=meta) for _ in range(2)]
        assert ids[0].structuredContent and ids[1].structuredContent
        sid = ids[0].structuredContent["session_id"]
        assert sid == ids[1].structuredContent["session_id"]
        status = await a.call_tool("session_status", {"session_id": sid})
        assert (
            status.structuredContent and status.structuredContent["session_id"] == sid
        )
        print("PASS concurrent cold start and long Unicode session IDs")
        bad = await a.call_tool("ssh_exec", {"ip": "192.0.2.1", "command": "no"})
        # Unknown targets are rejected before any SSH connection is attempted.
        assert bad.isError and not events
        one = await a.call_tool("open_session", {})
        two = await a.call_tool("open_session", {})
        assert one.structuredContent and two.structuredContent
        assert (
            one.structuredContent["session_id"] != two.structuredContent["session_id"]
            and not events
        )
        ref = {"session_id": "shared"}
        left = await run(a, "shared", "first")
        right = await run(c, "shared", "second")
        # Different MCP clients get separate connections even for the same session ID.
        assert left["master_pid"] != right["master_pid"]
        released = await a.call_tool("close_session", ref)
        assert released.structuredContent and released.structuredContent["closed"] == 1
        state = await c.call_tool("session_status", ref)
        assert state.structuredContent and state.structuredContent["idle"] == 1
        assert (await run(c, "shared", "reuse"))["reused"]
        assert not (await run(a, "shared", "reopened"))["reused"]
        print("PASS separate client identities, status and scoped close")
        first = await run(a, "same", "exit_test")
        # Remote exit code, stderr and cwd are reported; the master is reused.
        assert first["exit_code"] == 7 and "demo app" in str(first["stdout"]), first
        assert first["stderr"] == "test stderr"
        again = await run(a, "same", "large_test")
        assert again["reused"] and again["master_pid"] == first["master_pid"]
        assert again["stdout_truncated"] and again["stderr_truncated"]
        print("PASS inventory, metadata, allowlist, reuse, exit code and output caps")
        other = await run(b, "same", "other")
        assert other["master_pid"] != first["master_pid"] and not other["reused"]
        newer = await run(a, "new", "new")
        # Reusing the idle connection evicts the older session under max_per_ip=2.
        assert not newer["reused"] and (await run(b, "same", "again"))["reused"]
        print("PASS cross-project isolation and LRU")
        # Two concurrent long commands occupy both per-IP slots.
        jobs = [
            asyncio.create_task(run(a, "new", "wait_test_A")),
            asyncio.create_task(run(b, "same", "wait_test_B")),
        ]
        async with asyncio.timeout(5):
            while sum("wait_test" in e for e in events) < 2:
                await asyncio.sleep(0.01)
        busy = await a.call_tool("close_session", {"session_id": "new"})
        # Closing a busy session does not interrupt running commands.
        assert busy.structuredContent and busy.structuredContent["busy"] == 1
        jobs.append(asyncio.create_task(run(a, "c", "third")))
        await asyncio.sleep(0.1)
        jobs.append(asyncio.create_task(run(b, "d", "fourth")))
        results = await asyncio.gather(*jobs)
        assert all(r["exit_code"] == 0 for r in results), results
        # Queued requests waited for a slot rather than failing.
        assert all(int(str(r["queue_ms"])) > 500 for r in results[2:]), results
        print("PASS two stdio processes sharing the same IP limit and queue")
        lost = await run(a, "c", "drop_test")
        # Dropped connections and timeouts report unknown and discard the master.
        assert lost["status"] == "unknown", lost
        assert not (await run(a, "c", "next"))["reused"]
        assert sum("drop_test" in e for e in events) == 1
        timed = await run(a, "c", "wait_test_timeout", 1)
        assert timed["status"] == "unknown", timed
        assert not (await run(a, "c", "after_timeout"))["reused"]
        # Wait past idle_s=2 so the next command must open a fresh master.
        await asyncio.sleep(3.2)
        last = await run(a, "c", "after_idle")
        assert not last["reused"]
        print("PASS disconnect, timeout, no replay and idle eviction")
        pid = int(str(last["master_pid"]))
        os.kill(pid, 0)
        # Kill the broker; ssh_guard must detect EOF and clean up its SSH child.
        os.kill(int((runtime / "lock").read_text()), signal.SIGKILL)
        async with asyncio.timeout(5):
            while True:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.03)
        assert not (await run(a, "c", "after_crash"))["reused"]
        print("PASS broker crash, owned SSH cleanup and restart")


async def main() -> None:
    """Set up a temporary runtime, fake SSH server and run all loopback scenarios."""
    key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    TestServer.client_key = client_key.convert_to_public()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "client_key").write_bytes(client_key.export_private_key())
        (root / "client_key").chmod(0o600)
        (root / "home").mkdir()
        os.environ["HOME"] = str(root / "home")
        for path in SOURCE.glob("*.py"):
            shutil.copy(path, root)
        # Count only direct launches of the temporary copy.
        broker = root / "broker.py"
        broker.write_text(
            'if __name__ == "__main__":\n'
            '    with open("starts", "a") as counter:\n'
            '        counter.write("start\\n")\n' + broker.read_text()
        )
        (root / "pool.toml").write_text(
            "max_per_ip=2\nidle_s=2\nqueue_s=5\nmax_waiting=8\n"
        )
        # The runtime socket path mirrors common.RUNTIME for this temporary root.
        digest = hashlib.sha256(os.fsencode(root)).hexdigest()[:12]
        runtime = Path(f"/tmp/ssh-pool-{os.getuid()}-{digest}")
        assert not runtime.exists()
        async with asyncssh.listen(
            IP,
            0,
            server_factory=TestServer,
            server_host_keys=[key],
            process_factory=respond,
        ) as server:
            port = server.get_port()
            # Point the copied ssh_config at the ephemeral host key.
            (root / "known_hosts").write_bytes(
                f"[{IP}]:{port} ".encode() + key.export_public_key()
            )
            (root / "ssh_config").write_text(
                f'UserKnownHostsFile "{root}/known_hosts"\nGlobalKnownHostsFile /dev/null\n'
                f'IdentityAgent none\nIdentityFile "{root}/client_key"\nIdentitiesOnly yes\n'
            )
            try:
                await check(root, port, runtime)
                await temporary_client(root, port)
                await saved_client(root, port)
            finally:
                # Stop the broker and remove the temporary runtime directory.
                if (runtime / "lock").exists() and (runtime / "pool.sock").is_socket():
                    os.kill(int((runtime / "lock").read_text()), signal.SIGTERM)
                    async with asyncio.timeout(5):
                        while (runtime / "pool.sock").exists():
                            await asyncio.sleep(0.03)
                    (runtime / "lock").unlink()
                    runtime.rmdir()


if __name__ == "__main__":
    asyncio.run(main())
