"""Local Unix-socket broker that validates requests and coordinates host pools."""

import argparse
import asyncio
import fcntl
import json
import os
import signal
import stat
from pathlib import Path
from time import monotonic

from pydantic import TypeAdapter

from common import (
    RUNTIME,
    SOCKET,
    TEMPORARY_SECONDS,
    Limits,
    Request,
    SessionControl,
    TemporaryGrant,
    has_inventory,
    inventory_stamp,
)
from connection import Connection
from pool import HostPool

# Discriminated union of all messages accepted on the broker socket.
MESSAGE: TypeAdapter[Request | SessionControl | TemporaryGrant] = TypeAdapter(
    Request | SessionControl | TemporaryGrant
)


def prepare_runtime() -> None:
    """Create and validate the private broker socket directory.

    Raises:
        PermissionError: If the directory is not owned by the current user or
            does not have mode 0700.
    """
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    info = RUNTIME.lstat()
    # Reject pre-existing directories owned by another user or with looser permissions.
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise PermissionError(f"Socket directory must belong to the current user and have mode 0700: {RUNTIME}")


class Broker:
    """Manage request limits, temporary grants and per-host connection pools."""

    def __init__(self) -> None:
        """Load limits and initialize the broker's pools, handlers and grants."""
        self.limits = Limits.load()
        # Set of live master connections shared across all host pools.
        self.connections: set[Connection] = set()
        # Per-IP connection pools keyed by normalized target IP.
        self.pools: dict[str, HostPool] = {}
        # Active request-handler tasks, used for the global request limit and shutdown.
        self.handlers: set[asyncio.Task[None]] = set()
        # Temporary grants keyed by authorization token.
        self.grants: dict[str, TemporaryGrant] = {}
        # Inventory snapshots captured when each temporary grant was authorized.
        self.grant_stamps: dict[str, tuple[tuple[int, int, int, int] | None, ...]] = {}

    async def hold_grant(
        self,
        grant: TemporaryGrant,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Keep grant active while its client pipe remains open; revoke on closure.

        Args:
            grant: Temporary authorization submitted by the MCP process.
            reader: Client pipe used to detect EOF/disconnect.
            writer: Client pipe used to acknowledge readiness.

        Raises:
            ValueError: If the project became configured, changed during
                validation, or temporary grant limits were reached.
        """
        stamp = await asyncio.to_thread(inventory_stamp, Path(grant.project))
        async with asyncio.timeout(3):
            # Grants are only valid for unconfigured projects.
            if await asyncio.to_thread(has_inventory, Path(grant.project)):
                raise ValueError("This project has an inventory; use list_targets")
        # Detect directory changes that happened during the own-inventory check.
        if stamp != await asyncio.to_thread(inventory_stamp, Path(grant.project)):
            raise ValueError("Project configuration changed; authorize again")
        # Cap grants at 32 or half the request limit, whichever is smaller.
        if grant.token in self.grants or len(self.grants) >= min(
            32, self.limits.max_requests // 2
        ):
            raise ValueError("Temporary session unavailable; check session and request limits")
        # Revoke on pipe disconnect; never expose or persist the token.
        self.grants[grant.token] = grant
        self.grant_stamps[grant.token] = stamp
        try:
            writer.write(b'{"ready":true}\n')
            await asyncio.wait_for(writer.drain(), 5)
            try:
                # Block until the MCP process closes the pipe or the grant expires.
                await asyncio.wait_for(reader.read(1), TEMPORARY_SECONDS)
            except TimeoutError:
                # Expiry is a normal revocation path.
                return
        finally:
            # Always drop the grant and close any sessions using it when the pipe ends.
            self.grants.pop(grant.token, None)
            self.grant_stamps.pop(grant.token, None)
            host = self.pools.get(grant.target.ip)
            if host:
                await host.control(
                    SessionControl(
                        project=grant.project,
                        client_id=grant.client_id,
                        session_id=grant.session_id,
                        action="close",
                    ),
                    close_busy=True,
                )

    async def verify(self, req: Request) -> None:
        """Validate a request's target or temporary grant before execution.

        Args:
            req: Request about to be queued, connected or dispatched.

        Raises:
            ValueError: If the inventory target disappeared or the temporary
                authorization is missing, expired or mismatched.
        """
        if req.token is None:
            # Persistent inventory requests must still match the current file.
            await req.verify_target()
            return
        async with asyncio.timeout(3):
            configured = await asyncio.to_thread(has_inventory, Path(req.project))
            stamp = await asyncio.to_thread(inventory_stamp, Path(req.project))
        grant = self.grants.get(req.token)
        # Revoke a grant once an inventory appears or directory metadata changes.
        if configured or self.grant_stamps.get(req.token) != stamp:
            self.grants.pop(req.token, None)
            self.grant_stamps.pop(req.token, None)
            grant = None
        if (
            configured
            or not grant
            or grant.scope != req.scope
            or grant.target != req.target
        ):
            raise ValueError("Temporary authorization expired or target does not match; call prepare_ssh again")

    async def dispatch(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter | None = None
    ) -> dict[str, object] | None:
        """Validate and dispatch one message from reader; hold grant pipes until closed.

        Args:
            reader: Stream containing one JSON message line.
            writer: Client stream used to acknowledge grant readiness.

        Returns:
            Response dictionary for requests and session controls; None for a
            completed temporary grant pipe.

        Raises:
            TimeoutError: If reading the message or resolving the project times out.
            ConnectionAbortedError: If the client disconnects while a command runs.
            ValueError: On invalid messages, stale paths or failed validation.
        """
        raw = await asyncio.wait_for(reader.readline(), 5)
        req = MESSAGE.validate_json(raw)
        async with asyncio.timeout(3):
            project = await asyncio.to_thread(Path(req.project).resolve, strict=True)
        # Reject messages whose project changed since the client listed targets.
        if str(project) != req.project:
            raise ValueError("Project path changed")
        if isinstance(req, TemporaryGrant):
            if not writer:
                raise ValueError("Temporary session pipe is missing")
            await self.hold_grant(req, reader, writer)
            return None
        if isinstance(req, SessionControl):
            # Aggregate status/close results across every host pool.
            totals: dict[str, object] = {
                "idle": 0,
                "busy": 0,
                "waiting": 0,
                "closed": 0,
                "connections": [],
            }
            results = await asyncio.gather(
                *(host.control(req) for host in self.pools.values())
            )
            for counts in results:
                for key, value in counts.items():
                    if key == "connections":
                        totals["connections"].extend(value)  # type: ignore[union-attr]
                    else:
                        totals[key] = int(totals[key]) + int(value)  # type: ignore[arg-type]
            return dict(totals)
        await self.verify(req)
        # Lazily create the per-IP pool using shared connection accounting.
        pool = self.pools.setdefault(
            req.target.ip, HostPool(self.limits, self.connections)
        )
        job = asyncio.create_task(pool.run(req, lambda: self.verify(req)))
        # Stop waiting for the job if the client pipe closes early.
        eof = asyncio.create_task(reader.read(1))
        try:
            await asyncio.wait({job, eof}, return_when=asyncio.FIRST_COMPLETED)
            if job.done():
                return job.result()
            raise ConnectionAbortedError("MCP client disconnected")
        finally:
            # Cancel the remaining task and drain both to avoid pending-task warnings.
            for task in (eof, job):
                if not task.done():
                    task.cancel()
            await asyncio.gather(job, eof, return_exceptions=True)

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Handle one client connection while enforcing the global request limit.

        Args:
            reader: Client input stream.
            writer: Client output stream.
        """
        handler = asyncio.current_task()
        assert handler
        # Reject before dispatch once the global request counter is exhausted.
        if len(self.handlers) >= self.limits.max_requests:
            writer.write(json.dumps({"error": "Global request limit reached; command not executed"}).encode() + b"\n")
            writer.close()
            return
        self.handlers.add(handler)
        try:
            try:
                reply = await self.dispatch(reader, writer)
                # Grant pipes are long-lived and send their own acknowledgement.
                if reply is None:
                    return
            except TimeoutError:
                reply = {"error": "Request read or inventory validation timed out"}
            except (OSError, ValueError, RuntimeError) as exc:
                # Convert expected validation and runtime failures to JSON errors.
                reply = {"error": str(exc)}
            writer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 5)
        except (ConnectionError, TimeoutError):
            # Client went away or failed to accept the response; nothing left to send.
            return
        finally:
            writer.close()
            self.handlers.discard(handler)

    async def serve(self) -> None:
        """Serve local clients and reap idle pools until shutdown."""
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        # SIGTERM/SIGINT trigger a graceful shutdown of handlers and pools.
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, done.set)
        # Remove a stale socket before binding the private Unix socket.
        SOCKET.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(self.handle, SOCKET, limit=512 * 1024)
        active = monotonic()
        try:
            async with server:
                while not done.is_set():
                    try:
                        # Wake every second to reap idle or dead connections.
                        await asyncio.wait_for(done.wait(), 1)
                    except TimeoutError:
                        await asyncio.gather(
                            *(pool.reap() for pool in self.pools.values())
                        )
                        for ip, pool in list(self.pools.items()):
                            # Drop empty pools so the broker can exit when fully idle.
                            # A request may hold a pool reference before entering its queue.
                            if (
                                not self.handlers
                                and not pool.connections
                                and not pool.waiting
                            ):
                                del self.pools[ip]
                        if self.handlers or self.pools:
                            active = monotonic()
                        # Exit 30 seconds after all requests, pools and grants are gone.
                        elif monotonic() - active >= 30:
                            break
        finally:
            # Cancel in-flight handlers, force-close pools and clean the socket.
            for handler in self.handlers:
                handler.cancel()
            await asyncio.gather(*self.handlers, return_exceptions=True)
            await asyncio.gather(*(p.reap(True) for p in self.pools.values()))
            SOCKET.unlink(missing_ok=True)


def main() -> None:
    """Parse broker arguments, acquire the startup lock and serve requests.

    Raises:
        ValueError: If the inherited lock descriptor belongs to another pool.
    """
    # Create files and sockets readable only by the current user.
    os.umask(0o077)
    prepare_runtime()
    parser = argparse.ArgumentParser()
    # Internal option passed by server.open_pool to serialize broker launches.
    parser.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)
    fd = parser.parse_args().lock_fd
    path = RUNTIME / "lock"
    # Verify an inherited lock descriptor still refers to this pool's lock file.
    if fd is not None and not os.path.samestat(os.fstat(fd), path.stat()):
        raise ValueError("Startup lock does not match the current pool")
    with os.fdopen(fd, "a") if fd is not None else path.open("a") as lock:
        try:
            # Non-blocking lock: another broker already owns the pool, so exit quietly.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        # Record the broker PID for diagnostics and test cleanup.
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        asyncio.run(Broker().serve())


if __name__ == "__main__":
    main()
