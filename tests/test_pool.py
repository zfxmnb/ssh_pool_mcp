"""HostPool queue ordering, per-IP limits and slow-close handling tests."""

import asyncio
import unittest
from unittest.mock import patch

from common import Limits, Request, SessionControl, Target
from pool import HostPool


def request(key: str, port: int = 22) -> Request:
    """Build a request with a session key and target port."""
    return Request(
        project="/tmp/project",
        session_id=key,
        target=Target(ip="192.0.2.10", user="agent", port=port),
        command="pwd",
        cwd=None,
        timeout_s=5,
    )


class QueueTest(unittest.IsolatedAsyncioTestCase):
    """Verify FIFO fairness, serial reuse and capacity accounting in HostPool."""

    async def test_fifo_and_cancel(self) -> None:
        """Waiting requests are served in FIFO order and cancelled ones are removed."""
        pool = HostPool(Limits(max_per_ip=1, idle_s=15, queue_s=3, max_waiting=3))
        busy, _ = await pool.acquire(request("first"))
        tasks = [
            asyncio.create_task(pool.acquire(request(key)))
            for key in ("second", "cancelled", "third")
        ]
        await asyncio.sleep(0)
        self.assertEqual(len(pool.waiting), 3)
        tasks[1].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await tasks[1]
        self.assertEqual(len(pool.waiting), 2)
        async with pool.changed:
            busy.busy = False
            pool.changed.notify_all()
        second, _ = await asyncio.wait_for(tasks[0], 1)
        self.assertFalse(tasks[2].done())
        async with pool.changed:
            second.busy = False
            pool.changed.notify_all()
        third, _ = await asyncio.wait_for(tasks[2], 1)
        self.assertEqual(pool.connections, [third])
        self.assertFalse(pool.waiting)

    async def test_same_key_serial_different_port_shared_limit(self) -> None:
        """Same session runs serially; another port shares the per-IP limit."""
        pool = HostPool(Limits(max_per_ip=2, idle_s=15, queue_s=1, max_waiting=2))
        await pool.acquire(request("one"))
        blocked = asyncio.create_task(pool.acquire(request("one")))
        await asyncio.sleep(0)
        # A different port creates a second connection up to max_per_ip=2.
        other, reused = await pool.acquire(request("one", 2222))
        self.assertFalse(reused)
        self.assertEqual(other.key[-1], 2222)
        self.assertFalse(blocked.done())
        with self.assertRaises(TimeoutError):
            await blocked
        self.assertEqual(len(pool.connections), 2)
        self.assertFalse(pool.waiting)

    async def test_status_reports_detected_shell(self) -> None:
        """Session status exposes each connection's detected remote shell."""
        pool = HostPool(Limits(max_per_ip=1, idle_s=15, queue_s=3, max_waiting=3))
        conn, _ = await pool.acquire(request("one"))
        conn.shell = "powershell"
        conn.shell_path = "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        state = await pool.control(
            SessionControl(project="/tmp/project", session_id="one", action="status")
        )
        self.assertEqual(state["connections"][0]["shell"], "powershell")
        self.assertEqual(
            state["connections"][0]["shell_path"], conn.shell_path
        )

    async def test_status_skips_dead_idle_connection(self) -> None:
        """Dead idle connections are not reported as usable session shell info."""
        pool = HostPool(Limits(max_per_ip=1, idle_s=15, queue_s=3, max_waiting=3))
        conn, _ = await pool.acquire(request("one"))
        conn.busy = False
        state = await pool.control(
            SessionControl(project="/tmp/project", session_id="one", action="status")
        )
        self.assertEqual(state["idle"], 0)
        self.assertEqual(state["connections"], [])

    async def test_slow_close_does_not_hold_pool_lock_or_free_capacity(self) -> None:
        """Retiring a connection keeps capacity reserved until close completes."""
        pool = HostPool(Limits(max_per_ip=1, idle_s=15, queue_s=3, max_waiting=3))
        conn, _ = await pool.acquire(request("one"))
        conn.busy = False
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def close() -> None:
            entered.set()
            await finish.wait()

        with patch.object(conn, "close", close):
            async with asyncio.timeout(2):
                pending = asyncio.create_task(pool.acquire(request("two")))
                try:
                    await entered.wait()
                    # Status queries still work while a connection is closing.
                    state = await pool.control(
                        SessionControl(
                            project="/tmp/project", session_id="two", action="status"
                        )
                    )
                    self.assertEqual(state["waiting"], 1)
                    self.assertFalse(pending.done())
                    self.assertEqual(pool.connections, [conn])
                finally:
                    finish.set()
                replacement, reused = await pending
                self.assertFalse(reused)
                self.assertEqual(pool.connections, [replacement])
