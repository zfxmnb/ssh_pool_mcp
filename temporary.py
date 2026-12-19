"""Short-lived SSH authorization for unconfigured workspaces."""

import asyncio
import base64
import json
import os
import shutil
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict

from common import TEMPORARY_SECONDS, TemporaryGrant, Target


def approval_schema(schema: dict) -> None:
    """Remove root metadata unsupported by some MCP clients."""
    schema.pop("title", None)
    schema.pop("description", None)


class Approval(BaseModel):
    """Represent the user response to an authorization form."""

    model_config = ConfigDict(json_schema_extra=approval_schema)

    # True when the user explicitly allows the temporary connection.
    allow: bool


class ApprovalNotGranted(Exception):
    """Explain why an MCP confirmation did not authorize an action."""


async def windows_approval(message: str) -> bool:
    """Ask the Windows desktop user directly; only Yes grants authorization."""
    powershell = shutil.which("powershell.exe")
    if not powershell:
        raise RuntimeError("Windows confirmation unavailable: powershell.exe was not found")
    encoded_message = base64.b64encode(message.encode("utf-8")).decode("ascii")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        f"$m=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded_message}')); "
        "$r=[Windows.Forms.MessageBox]::Show($m,'SSH Pool MCP',"
        "[Windows.Forms.MessageBoxButtons]::YesNo,[Windows.Forms.MessageBoxIcon]::Warning,"
        "[Windows.Forms.MessageBoxDefaultButton]::Button2); "
        "[Console]::WriteLine($r.ToString())"
    )
    encoded_script = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    proc = await asyncio.create_subprocess_exec(
        powershell, "-NoProfile", "-NonInteractive",
        "-EncodedCommand", encoded_script, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), 120)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError(f"Windows confirmation failed; not authorized: {stderr.decode(errors='replace')[:300]}")
    return stdout.decode(errors="replace").strip() == "Yes"


async def macos_approval(message: str) -> bool:
    """Show the native macOS confirmation dialog, defaulting to cancel."""
    script = """
    on run argv
        try
            set answer to display dialog (item 1 of argv) with title "SSH Pool MCP" buttons {"Cancel", "Allow"} default button "Cancel" giving up after 90
            if gave up of answer then return "Expired"
            return button returned of answer
        on error number -128
            return "Cancel"
        end try
    end run
    """
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/osascript", "-e", script, message,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), 95)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError(f"Local confirmation failed; not authorized: {stderr.decode(errors='replace')[:300]}")
    if stdout.decode().strip() == "Expired":
        raise TimeoutError("Local confirmation timed out")
    return stdout.decode().strip() == "Allow"


async def desktop_approval(message: str) -> bool:
    """Ask the local desktop user without relying on the MCP client."""
    if sys.platform == "darwin":
        return await macos_approval(message)
    if sys.platform == "linux" and "microsoft" in os.uname().release.lower():
        return await windows_approval(message)
    raise RuntimeError("Local confirmation requires macOS or Windows with WSL")


async def confirm(ctx: Context, target: Target) -> bool:
    """Ask the client to authorize temporary SSH access to target.

    Args:
        ctx: MCP tool context providing client elicitation capabilities.
        target: Validated target to describe in the confirmation prompt.

    Returns:
        True if the user approved the authorization.

    Raises:
        ValueError: If no MCP form or macOS dialog is available.
        TimeoutError: If the client form does not respond within 120 seconds.
        RuntimeError: If the macOS confirmation dialog fails.
    """
    message = (
        f"Allow this session to execute SSH commands on this host?\n"
        f"IP: {target.ip}\nUser: {target.user}\nPort: {target.port}\n"
        f"Initial directory: {target.cwd}\nValid for {TEMPORARY_SECONDS // 60} minutes; project configuration will not be saved."
    )
    return await ask_approval(ctx, message)


async def ask_approval(ctx: Context, message: str) -> bool:
    """Request explicit approval using an MCP form or macOS dialog.

    Args:
        ctx: MCP tool context providing client capabilities.
        message: Confirmation text shown to the user.

    Returns:
        True only when the user explicitly accepts.

    Raises:
        ValueError: If the platform cannot show a confirmation dialog.
        TimeoutError: If the client form times out.
        RuntimeError: If osascript fails.
    """
    if os.environ.get("SSH_POOL_APPROVAL") == "windows":
        return await windows_approval(message)
    params = ctx.session.client_params
    cap = params.capabilities.elicitation if params else None
    # Prefer the client's MCP form when supported; fall back to macOS dialog otherwise.
    if cap is not None and (cap.form is not None or cap.url is None):
        async with asyncio.timeout(120):
            result = await ctx.elicit(
                message + "\nTo approve, select the allow field and submit the form.",
                Approval,
            )
        # Only an explicit "accept" with allow=True authorizes the action.
        if result.action != "accept":
            raise ApprovalNotGranted(f"Confirmation form returned {result.action!r}")
        if result.data is None or result.data.allow is not True:
            raise ApprovalNotGranted("Confirmation was submitted without selecting allow")
        return True
    if sys.platform != "darwin":
        raise ValueError("Authorization requires an MCP form-capable client or macOS confirmation dialog")
    return await macos_approval(message)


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
        """Initialize an empty set of leases and the confirmation guard."""
        # Active leases keyed by temporary session ID.
        self.active: dict[str, Lease] = {}
        # Guard preventing overlapping confirmation dialogs in this process.
        self.prompting = False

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
