"""Short-lived SSH authorization for unconfigured workspaces."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from common import TemporaryGrant


@dataclass
class Lease:
    """Track one temporary grant, its client pipe and watcher task."""

    # Broker-side authorization record including target and token.
    grant: TemporaryGrant
    # Chat thread that created the grant; None when the client provides no threadId.
    thread: str | None
    # Open broker pipe whose lifetime keeps the grant alive.
    writer: asyncio.StreamWriter
    # Task watching the pipe for closure.
    watcher: asyncio.Task[None]


class TemporarySessions:
    """Track temporary SSH grants owned by this MCP process."""

    def __init__(self) -> None:
        """Initialize an empty set of leases."""
        # Active leases keyed by temporary session ID.
        self.active: dict[str, Lease] = {}

    def lookup(self, sid: str, client: str, thread: str | None) -> Lease:
        """Find an active session for sid, client and thread or reject it.

        Args:
            sid: Temporary session ID.
            client: Current MCP client name.
            thread: Current chat thread ID, or None.

        Returns:
            Lease matching the session, client and thread.

        Raises:
            ValueError: If no matching active temporary session exists.
        """
        lease = self.active.get(sid)
        # Enforce ownership by chat thread and client to prevent cross-chat use.
        if not lease or lease.thread != thread or lease.grant.client_id != client:
            raise ValueError("Call prepare_ssh first and use the valid session_id returned for this chat")
        return lease

    async def watch(
        self, sid: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Remove authorization when its broker pipe closes.

        Args:
            sid: Temporary session ID watched by this task.
            reader: Broker pipe reader; EOF signals grant revocation.
            writer: Broker pipe writer to close after cleanup.
        """
        try:
            # Block until the broker closes the grant pipe (expiry or crash).
            await reader.read(1)
        except ConnectionError:
            return
        finally:
            self.active.pop(sid, None)
            writer.close()

    async def start(
        self,
        grant: TemporaryGrant,
        thread: str | None,
        connect: Callable[
            [], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
        ],
    ) -> None:
        """Open a broker grant pipe and register the resulting session.

        Args:
            grant: Temporary grant to submit to the broker.
            thread: Chat thread ID owning the grant, or None.
            connect: Async factory returning a broker connection.

        Raises:
            ConnectionError: If the broker disconnects before acknowledging.
            ValueError: If the broker rejects the grant.
            TimeoutError: If submission takes longer than 6 seconds.
        """
        reader, writer = await connect()
        try:
            async with asyncio.timeout(6):
                writer.write(grant.model_dump_json().encode() + b"\n")
                await writer.drain()
                line = await reader.readline()
                if not line:
                    raise ConnectionError("Pool disconnected; authorization was not established")
                reply = json.loads(line)
                # The broker must explicitly acknowledge readiness.
                if reply.get("ready") is not True:
                    raise ValueError(reply.get("error", "Temporary authorization failed"))
            sid = grant.session_id
            # Watch the pipe so the lease is removed if the broker expires or drops it.
            task = asyncio.create_task(self.watch(sid, reader, writer))
            self.active[sid] = Lease(grant, thread, writer, task)
        except BaseException:
            # Close the pipe on any failure so the broker does not keep a stray grant.
            writer.close()
            raise

    async def revoke(self, lease: Lease) -> None:
        """Close the grant pipe and wait for its watcher to finish.

        Args:
            lease: Temporary session lease to revoke.
        """
        self.active.pop(lease.grant.session_id, None)
        lease.writer.close()
        await asyncio.wait_for(lease.watcher, 6)
