"""Per-IP connection scheduling with shared global capacity limits."""

import asyncio
import logging
from collections.abc import Callable, Awaitable
from time import monotonic

from common import Limits, Request, SessionControl
from connection import Connection


class HostPool:
    """Schedule SSH connections for one IP using shared global capacity."""

    def __init__(self, limits: Limits, shared: set[Connection] | None = None):
        """Apply limits and optionally share the global connection set across pools.

        Args:
            limits: Validated pool and global limits.
            shared: Shared set of all live connections; created when omitted.
        """
        self.limits = limits
        # Shared global connection set used to enforce max_connections.
        self.shared = shared if shared is not None else set()
        # Connections owned by this IP (including ones being retired).
        self.connections: list[Connection] = []
        # Requests waiting for a slot, ordered by arrival (FIFO).
        self.waiting: list[Request] = []
        # Condition notified whenever slot availability or state changes.
        self.changed = asyncio.Condition()
        # Closing connections mapped to their cleanup tasks; they still count toward capacity.
        self.closing: dict[Connection, asyncio.Task[None]] = {}
        # Busy connections marked for retirement as soon as their command completes.
        self.close_on_release: set[Connection] = set()

    def available(self, req: Request) -> bool:
        """Return whether req can obtain an existing or new per-IP slot.

        Args:
            req: Request to test for schedulability.

        Returns:
            True if a matching idle connection exists, the per-IP limit is not
            reached, or an idle connection can be evicted while closing.
        """
        for conn in self.connections:
            # Requests with the same key reuse their connection when it is idle.
            if conn.key == req.key:
                return not conn.busy
        # Allow a new connection under the per-IP cap, or eviction when no closing is active.
        return len(self.connections) < self.limits.max_per_ip or (
            not self.closing and any(not conn.busy for conn in self.connections)
        )

    def retire(self, conn: Connection) -> asyncio.Task[None]:
        """Reserve conn for closure and schedule its asynchronous cleanup.

        Args:
            conn: Connection to close and remove from capacity accounting.

        Returns:
            Task running the connection's discard/cleanup coroutine.
        """
        # Reserve capacity under the lock until the process has closed.
        conn.busy = True
        task = asyncio.create_task(self.discard(conn))
        self.closing[conn] = task
        return task

    async def discard(self, conn: Connection) -> None:
        """Close conn and release its per-host and shared capacity.

        Args:
            conn: Connection being retired.
        """
        try:
            async with asyncio.timeout(5):
                await conn.close()
        except (OSError, RuntimeError):
            # Log cleanup failures but still release capacity.
            logging.exception("Failed to close SSH master for %s", conn.host)
        finally:
            async with self.changed:
                self.connections.remove(conn)
                self.shared.discard(conn)
                del self.closing[conn]
                self.changed.notify_all()

    async def acquire(self, req: Request) -> tuple[Connection, bool]:
        """Reserve a connection for req and report whether it was reused.

        Args:
            req: Request to schedule.

        Returns:
            Tuple of (reserved connection marked busy, True when reused from
            the pool).

        Raises:
            RuntimeError: If the per-IP queue or global connection limit is full.
            TimeoutError: If no slot becomes available within queue_s.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.limits.queue_s
        async with asyncio.timeout_at(deadline), self.changed:
            if len(self.waiting) >= self.limits.max_waiting:
                raise RuntimeError("The queue for this IP is full; command not executed")
            self.waiting.append(req)
            try:
                while True:
                    if loop.time() >= deadline:
                        raise TimeoutError
                    # Only the earliest schedulable request may take a slot (FIFO fairness).
                    first = next((r for r in self.waiting if self.available(r)), None)
                    if first is not req:
                        await self.changed.wait()
                        continue
                    match = next(
                        (c for c in self.connections if c.key == req.key), None
                    )
                    if match:
                        # Reuse the matching connection only if alive and not idle-expired.
                        if (
                            match.alive()
                            and monotonic() - match.last_used < self.limits.idle_s
                        ):
                            match.busy = True
                            return match, True
                        # Otherwise retire it and wait for capacity to free up.
                        self.retire(match)
                    elif len(self.connections) >= self.limits.max_per_ip:
                        # Evict the least-recently-used idle connection, preferring dead ones.
                        idle = (c for c in self.connections if not c.busy)
                        self.retire(min(idle, key=lambda c: (c.alive(), c.last_used)))
                    else:
                        if len(self.shared) >= self.limits.max_connections:
                            raise RuntimeError("Global SSH connection limit reached; close idle sessions. Command not executed")
                        # Create a new connection reserved for this request.
                        new = Connection(req)
                        new.busy = True
                        self.connections.append(new)
                        self.shared.add(new)
                        return new, False
                    await self.changed.wait()
            finally:
                # Always remove the request from the queue and wake waiters.
                self.waiting = [r for r in self.waiting if r is not req]
                self.changed.notify_all()

    async def release(self, conn: Connection, keep: bool) -> None:
        """Return a healthy connection to the pool or close and discard it.

        Args:
            conn: Connection currently held by a request.
            keep: Whether the connection is still healthy and reusable.
        """
        async with self.changed:
            # A connection flagged during close_session(close_busy=True) is retired now.
            if conn in self.close_on_release:
                self.close_on_release.discard(conn)
                keep = False
            if keep:
                conn.last_used = monotonic()
                conn.busy = False
                self.changed.notify_all()
                return
            closing = self.retire(conn)
        # Wait for cleanup outside the pool lock so other operations can proceed.
        await asyncio.shield(closing)

    async def run(
        self, req: Request, verify: Callable[[], Awaitable[None]] | None = None
    ) -> dict[str, object]:
        """Acquire a connection, revalidate req and execute it with cleanup.

        Args:
            req: Request to execute.
            verify: Optional async revalidation callback run before connecting
                and dispatch; defaults to req.verify_target.

        Returns:
            Result dictionary including status, reuse info and command output,
            or timeout/error status when the command was not executed.
        """
        verify = verify or req.verify_target
        start = monotonic()
        try:
            conn, reused = await self.acquire(req)
        except TimeoutError:
            return {"status": "queue_timeout", "error": "Queue timeout; command not executed"}
        wait_ms = round((monotonic() - start) * 1000)
        # Default to discarding the connection unless execution proves it healthy.
        keep = False
        try:
            if not reused:
                await verify()
                try:
                    await conn.connect()
                except TimeoutError:
                    return {"status": "connect_timeout", "error": "Connection timeout; command not executed"}
            # Revalidate after waiting or connecting, including reused connections.
            await verify()
            assert conn.master
            info = {
                "reused": reused,
                "master_pid": conn.ssh_pid,
                "queue_ms": wait_ms,
                "shell": conn.shell,
                "shell_path": conn.shell_path,
            }
            try:
                result = await conn.execute(req)
            except TimeoutError:
                return {**info, "status": "unknown", "error": "Execution timed out; remote state is unknown. Do not retry automatically"}
            # Only keep a connection whose command completed and whose master is alive.
            keep = result["status"] == "completed" and conn.alive()
            return {**info, **result}
        finally:
            # Complete cleanup before propagating cancellation.
            cleanup = asyncio.create_task(self.release(conn, keep))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                # Finish release even when the request task itself was cancelled.
                await asyncio.shield(cleanup)
                raise

    async def control(self, req: SessionControl, close_busy: bool = False) -> dict[str, object]:
        """Inspect or close a session; optionally retire busy connections on release.

        Args:
            req: SessionControl indicating status or close for a scope.
            close_busy: Also mark busy matching connections for retirement.

        Returns:
            Counts of idle, busy, waiting and closed connections/requests for
            this pool, plus per-connection shell info when inspecting status.
        """
        closing = []
        connections: list[dict[str, object]] = []
        async with self.changed:
            waiting = sum(r.scope == req.scope for r in self.waiting)
            idle = busy = 0
            for conn in self.connections:
                if conn.key[:3] != req.scope:
                    continue
                if conn.busy:
                    busy += 1
                    # Busy connections are never interrupted; optionally retire on release.
                    if close_busy and conn not in self.closing:
                        self.close_on_release.add(conn)
                elif req.action == "close":
                    closing.append(self.retire(conn))
                elif conn.alive():
                    idle += 1
                if req.action == "status" and (conn.busy or conn.alive()):
                    # 会话信息携带远端 shell 类型，供 agent 选择命令风格。
                    connections.append(
                        {
                            "ip": conn.key[3],
                            "user": conn.key[4],
                            "port": conn.key[5],
                            "busy": conn.busy,
                            "shell": conn.shell,
                            "shell_path": conn.shell_path,
                        }
                    )
        # Wait for scheduled closures without holding the pool lock.
        await asyncio.gather(*(asyncio.shield(t) for t in closing))
        return {
            "idle": idle,
            "busy": busy,
            "waiting": waiting,
            "closed": len(closing),
            "connections": connections,
        }

    async def reap(self, shutdown: bool = False) -> None:
        """Retire expired or dead idle connections, or all idle connections on shutdown.

        Args:
            shutdown: When True, retire every idle connection.
        """
        async with self.changed:
            for conn in self.connections:
                expired = monotonic() - conn.last_used >= self.limits.idle_s
                if not conn.busy and (shutdown or expired or not conn.alive()):
                    self.retire(conn)
            closing = list(self.closing.values())
        await asyncio.gather(*(asyncio.shield(t) for t in closing))
