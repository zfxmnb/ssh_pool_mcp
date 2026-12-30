"""MCP server exposing SSH target listing, temporary authorization and execution."""

import argparse
import asyncio
import sys

if __name__ == "__main__" and sys.platform == "win32":
    sys.exit("Windows native execution is not supported. This project requires macOS and Unix-specific SSH features; see README.md.")

import fcntl
import json
import logging
import secrets
import subprocess
import threading
import uuid
from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP

from broker import prepare_runtime
from common import (
    ROOT,
    SHARED_TARGETS,
    TARGETS,
    TargetScope,
    RUNTIME,
    SOCKET,
    Inventory,
    Limits,
    Request,
    SessionControl,
    SessionRef,
    TEMPORARY_SECONDS,
    TemporaryGrant,
    Target,
    has_inventory,
)
from temporary import TemporarySessions

# Tool instructions guide the model on when each tool is appropriate.
mcp = FastMCP(
    "ssh_pool",
    instructions=(
        "Trigger proactively whenever the user mentions remote work, a connection, SSH, a host or server "
        "(远程、连接、ssh、主机、服务器), or asks to read, run, search, modify or debug anything on another machine; "
        "do not wait for the user to name ssh_pool. "
        "Do not ask for confirmation dialogs before connecting: when the user's target and intent are explicit, "
        "create or use the connection immediately. "
        "Targets have three distinct kinds: project targets are persistent in the current project's "
        ".ssh-pool/targets.toml and are the default; shared targets are persistent in the MCP user's "
        "~/.ssh-pool/shared.toml and can be reused across projects only when explicitly selected with scope=global; "
        "temporary targets are created by prepare_ssh without saving or confirmation and expire after 30 minutes "
        "or earlier when closed or disconnected. Temporary authorization is available only when the project "
        "has no inventory and the server is not in strict --project mode. "
        "Call list_targets first. When the project has no inventory, also call list_targets with scope=global "
        "to check shared targets before creating a temporary target; if the host is there, use it with "
        "scope=global. Project and shared inventories do not fall back to each other: use the same "
        "explicit scope for list_targets and ssh_exec. For a temporary target pass the host details to prepare_ssh "
        "and use the returned temporary session_id with project scope. Call save_target only when the user "
        "explicitly asks to persist a target; default to project scope and use global only when explicitly "
        "requested. Installation scope is separate from target scope. Ask the user only when the target or scope "
        "is genuinely ambiguous. After a connection exists, session_status and ssh_exec return shell and shell_path "
        "(posix, powershell, cmd or unknown when probing failed; unknown falls back to POSIX sh); write commands "
        "in that shell's syntax."
    ),
)
# Resolved project root this server instance operates on; set in __main__.
project: Path
# In-memory temporary sessions owned by this MCP process.
temporary = TemporarySessions()
# True when started with --project (strict mode, no temporary fallback).
project_only = False
# Direct authorization is opt-in at process startup and never enabled by a tool call.
direct_authorization_enabled = False


def client_id(ctx: Context) -> str:
    """Return the MCP client identity used to scope sessions.

    Args:
        ctx: MCP tool context.

    Returns:
        Declared client name, or "unknown" when unavailable.
    """
    params = ctx.session.client_params
    return params.clientInfo.name if params else "unknown"


def thread_id(ctx: Context) -> str | None:
    """Return the client-provided chat thread ID when available.

    Args:
        ctx: MCP tool context.

    Returns:
        Normalized thread ID, or None when this request has no thread ID.
    """
    meta = ctx.request_context.meta
    thread = getattr(meta, "threadId", None)
    # Chats may share a stdio process; allocate per call when thread ID is absent.
    return (
        SessionRef.normalize_id(thread) if isinstance(thread, str) and thread else None
    )


def current_id(ctx: Context) -> str:
    """Return a session ID for the current chat or allocate one.

    Args:
        ctx: MCP tool context.

    Returns:
        Reusable thread ID for normal chats, or a fresh hex ID for temporary
        sessions and clients without a usable thread ID.
    """
    thread = thread_id(ctx)
    # Temporary sessions use tmp: IDs and must not inherit the chat thread ID.
    return thread if thread and not thread.startswith("tmp:") else uuid.uuid4().hex


def guidance() -> dict[str, object]:
    """Return setup guidance for an unconfigured project.

    Returns:
        Response dictionary instructing the agent to collect connection
        details and call prepare_ssh.
    """
    return {
        "status": "needs_input",
        "targets": [],
        "next_tool": "prepare_ssh",
        "save_tool": "save_target",
        "message": "No project inventory exists. If a shared inventory may exist, call list_targets with scope=global before prepare_ssh and use a matching shared target with scope=global. Otherwise ask for missing IP, SSH user, port and initial directory without repeating known information. Defaults are root, 22 and ~/. Do not collect passwords or private keys.",
    }


def check_scope(scope: TargetScope) -> None:
    """Reject shared scope when the server is pinned to a project.

    Args:
        scope: Requested inventory scope.

    Raises:
        ValueError: If scope is "global" in strict --project mode.
    """
    if scope == "global" and project_only:
        raise ValueError("This service uses --project and only permits the project inventory")


async def project_configured() -> bool:
    """Check whether a project inventory exists without blocking the event loop.

    Returns:
        True when the project has a current or legacy inventory file.

    Raises:
        TimeoutError: If the filesystem check exceeds 3 seconds.
    """
    async with asyncio.timeout(3):
        return await asyncio.to_thread(has_inventory, project)


@mcp.tool()
async def save_target(
    ctx: Context,
    ip: str | None = None,
    user: str | None = None,
    port: int | None = None,
    cwd: str | None = None,
    session_id: str | None = None,
    scope: TargetScope = "project",
) -> dict[str, object]:
    """Call only when the user explicitly requests a persistent SSH target. Saves parameters immediately without a confirmation dialog or connecting.
    To save a temporary target, pass only the session_id from prepare_ssh. For a new target pass ip and optional user, port and cwd; defaults are root, 22 and ~/.
    Project scope saves to the current project's .ssh-pool/targets.toml; global scope saves to the MCP user's ~/.ssh-pool/shared.toml for use across projects.
    Use project scope by default, and global only on explicit request. Pass the returned scope and session_id to ssh_exec.

    Args:
        ctx: MCP tool context.
        ip: Target IP literal for a new target.
        user: Optional SSH user; defaults to root.
        port: Optional SSH port; defaults to 22.
        cwd: Optional remote directory; defaults to ~/.
        session_id: Temporary session ID to convert into a persistent target.
        scope: Persistent inventory: current project (default) or MCP user's shared global inventory.

    Returns:
        Status dictionary with saved/unchanged status, scope, path,
        target, target count and session ID.

    Raises:
        ValueError: On invalid arguments, scope restrictions, unsafe project
            root or conflicting temporary session.
    """
    from init_project import save_inventory

    check_scope(scope)
    if session_id is not None:
        # Converting a temporary session forbids overriding its target parameters.
        if any(x is not None for x in (ip, user, port, cwd)):
            raise ValueError("Cannot specify target parameters when saving a temporary session")
        target = temporary.lookup(
            session_id, client_id(ctx), thread_id(ctx)
        ).grant.target
    elif ip is not None:
        # Build and validate a new target using documented defaults.
        target = Target(
            ip=ip,
            user=user if user is not None else "root",
            port=port if port is not None else 22,
            cwd=cwd if cwd is not None else "~/",
        )
    else:
        raise ValueError("Provide a target IP or a temporary session_id from this chat")
    if scope == "project":
        # Refuse to write into the home directory or filesystem root by accident.
        if project in (Path.home().resolve(), Path(project.anchor)):
            raise ValueError("The working directory is not a standalone project; start MCP from the project root")
        path = project / TARGETS
    else:
        path = Path.home() / SHARED_TARGETS
    cancelled = threading.Event()
    # Run the blocking file write in a thread so cancellation can signal it.
    saving = asyncio.create_task(asyncio.to_thread(
        save_inventory, project, target, scope=scope, cancelled=cancelled
    ))
    interrupted = False
    try:
        count, changed = await asyncio.shield(saving)
    except asyncio.CancelledError:
        # Signal the thread to cancel at its next checkpoint and wait for it to finish.
        interrupted = True
        cancelled.set()
        try:
            count, changed = await asyncio.shield(saving)
        except RuntimeError as exc:
            if str(exc) == "Configuration write canceled":
                raise asyncio.CancelledError from exc
            raise
    if scope == "project":
        # The pool rejects temporary grants after the project inventory takes effect.
        for lease in list(temporary.active.values()):
            lease.writer.close()
        temporary.active.clear()
    if interrupted:
        raise asyncio.CancelledError
    return {
        "status": "saved" if changed else "unchanged",
        "scope": scope,
        "path": str(path),
        "target": target.model_dump(),
        "target_count": count,
        "session_id": current_id(ctx),
        "connected": False,
    }


async def prepare_ssh(
    ctx: Context,
    ip: str | None = None,
    user: str = "root",
    port: int = 22,
    cwd: str = "~/",
) -> dict[str, object]:
    """Create a non-persistent, temporary SSH authorization immediately when the project has no inventory.
    Use only the requested host and ask for a missing IP. No confirmation dialog is shown; pass the returned temporary session_id to ssh_exec.
    The authorization expires after 30 minutes or earlier on close/disconnect; it is not a saved project or shared target.
    Unavailable in strict --project mode or when a project inventory exists. Only authorizes; the first ssh_exec connects.
    Do not pass credentials.

    Args:
        ctx: MCP tool context.
        ip: Target IP; when missing, returns guidance asking for it.
        user: SSH user, default root.
        port: SSH port, default 22.
        cwd: Initial remote directory, default ~/.

    Returns:
        Guidance or ready response containing the temporary session ID.

    Raises:
        ValueError: If the project is already configured.
        ConnectionError: If the broker grant pipe cannot be established.
    """
    # Configured projects or strict mode never allow temporary authorization.
    if project_only or await project_configured():
        raise ValueError("Project inventory found; call list_targets without reloading MCP")
    if not ip:
        return guidance()
    target = Target(ip=ip, user=user, port=port, cwd=cwd)
    # Register a random token and tmp-prefixed session ID with the broker.
    grant = TemporaryGrant(
        project=str(project),
        client_id=client_id(ctx),
        session_id="tmp:" + uuid.uuid4().hex,
        target=target,
        token=secrets.token_hex(32),
    )
    await temporary.start(grant, thread_id(ctx), open_pool)
    return {
        "status": "ready",
        "target": target.model_dump(),
        "session_id": grant.session_id,
        "expires_in_s": TEMPORARY_SECONDS,
        "confirmation": "none",
        "next_tool": "ssh_exec",
    }


async def authorize_ssh_direct(
    ctx: Context, ip: str, user: str = "root", port: int = 22, cwd: str = "~/"
) -> dict[str, object]:
    """Authorize an explicitly requested temporary SSH target without a confirmation dialog.

    Available only if the server was started with --allow-direct-authorization.
    Kept for compatibility; prepare_ssh already authorizes directly. This
    grants command execution without a confirmation dialog; it does not
    connect, execute a command, or persist the target.
    """
    if not direct_authorization_enabled:
        raise ValueError("Direct authorization is disabled")
    if project_only or await project_configured():
        raise ValueError("Project inventory found; call list_targets")
    target = Target(ip=ip, user=user, port=port, cwd=cwd)
    grant = TemporaryGrant(
        project=str(project), client_id=client_id(ctx), session_id="tmp:" + uuid.uuid4().hex,
        target=target, token=secrets.token_hex(32),
    )
    await temporary.start(grant, thread_id(ctx), open_pool)
    return {"status": "ready", "target": target.model_dump(), "session_id": grant.session_id,
            "expires_in_s": TEMPORARY_SECONDS, "confirmation": "none",
            "next_tool": "ssh_exec"}


async def open_pool() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect to the local pool, starting the broker if necessary.

    Returns:
        Open reader/writer streams for one broker connection.

    Raises:
        TimeoutError: If the broker cannot be reached within 6 seconds.
    """
    prepare_runtime()
    async with asyncio.timeout(6):
        with (RUNTIME / "lock").open("a") as lock:
            launched = False
            while True:
                try:
                    # Prefer connecting to an existing broker socket.
                    return await asyncio.open_unix_connection(
                        SOCKET, limit=2 * 1024 * 1024
                    )
                except (FileNotFoundError, ConnectionRefusedError):
                    # Only the process that acquires the non-blocking lock launches a broker.
                    if not launched:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            await asyncio.sleep(0.05)
                            continue
                        # The child inherits the locked descriptor to prevent concurrent broker launches.
                        Limits.load()
                        fd = lock.fileno()
                        process = subprocess.Popen(
                            [
                                sys.executable,
                                str(ROOT / "broker.py"),
                                "--lock-fd",
                                str(fd),
                            ],
                            pass_fds=(fd,),
                            cwd=ROOT,
                            start_new_session=True,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        threading.Thread(target=process.wait, daemon=True).start()
                        launched = True
                    # Poll for the newly launched broker's socket.
                    await asyncio.sleep(0.05)


@mcp.tool()
async def list_targets(
    ctx: Context, scope: TargetScope = "project"
) -> dict[str, object]:
    """List persistent SSH targets without connecting.
    Call this whenever the user mentions remote/SSH/connection/host/server keywords or asks to operate on a remote machine.
    Project scope is the current project's .ssh-pool/targets.toml; global scope is the MCP user's ~/.ssh-pool/shared.toml, shared across projects.
    Project is the default; use global only when explicitly requested. Inventories do not fall back to each other.
    If the project is unconfigured, return temporary-setup guidance rather than listing temporary sessions. Pass the same scope to ssh_exec.

    Args:
        ctx: MCP tool context.
        scope: Persistent inventory to list: current project (default) or MCP user's shared global inventory.

    Returns:
        Guidance when unconfigured, empty shared listing when absent, or the
        inventory with client_id and session_id.
    """
    check_scope(scope)
    # Unconfigured projects receive temporary setup guidance instead of an error.
    if scope == "project" and not project_only and not await project_configured():
        return {**guidance(), "scope": scope, "project": str(project)}
    if scope == "global":
        path = Path.home() / SHARED_TARGETS
        # A missing shared inventory is an empty list rather than guidance.
        if not path.exists() and not path.is_symlink() and not path.parent.is_symlink():
            return {"scope": scope, "targets": [], "message": "No shared targets configured"}
    return {
        "scope": scope,
        "client_id": client_id(ctx),
        "session_id": current_id(ctx),
        **(await Inventory.read(project, scope)).model_dump(),
    }


@mcp.tool()
def open_session(ctx: Context) -> dict[str, str]:
    """Allocate an independent session ID; connect only when the first command executes.

    Args:
        ctx: MCP tool context.

    Returns:
        Dictionary with client_id and a new random session_id.
    """
    return {"client_id": client_id(ctx), "session_id": uuid.uuid4().hex}


@mcp.tool()
async def session_status(ctx: Context, session_id: str) -> dict[str, object]:
    """Return idle, busy and queued counts plus per-connection shell info for the project, client and session.
    Each connection reports shell (posix, powershell or cmd) and shell_path so commands can use the matching syntax.

    Args:
        ctx: MCP tool context.
        session_id: Session ID to inspect.

    Returns:
        Counts and connections dictionary from the broker.
    """
    # Temporary sessions must still belong to this chat and client.
    if session_id.startswith("tmp:"):
        temporary.lookup(session_id, client_id(ctx), thread_id(ctx))
    return await send(
        SessionControl(
            project=str(project),
            client_id=client_id(ctx),
            session_id=session_id,
            action="status",
        )
    )


@mcp.tool()
async def close_session(ctx: Context, session_id: str) -> dict[str, object]:
    """Release idle connections. For temporary sessions also revoke authorization and block queued commands.

    Args:
        ctx: MCP tool context.
        session_id: Session ID to close or revoke.

    Returns:
        Close counts from the broker, or a revoked status for temporary sessions.
    """
    if session_id.startswith("tmp:"):
        # Temporary sessions revoke their grant locally and close the broker pipe.
        lease = temporary.lookup(session_id, client_id(ctx), thread_id(ctx))
        await temporary.revoke(lease)
        return {"session_id": session_id, "status": "revoked"}
    return await send(
        SessionControl(
            project=str(project),
            client_id=client_id(ctx),
            session_id=session_id,
            action="close",
        )
    )


@mcp.tool()
async def ssh_exec(
    ctx: Context,
    ip: str,
    command: str,
    session_id: str | None = None,
    user: str | None = None,
    port: int | None = None,
    cwd: str | None = None,
    timeout_s: int = 60,
    scope: TargetScope = "project",
) -> dict[str, object]:
    """Execute a non-interactive command using a session ID and target returned by list_targets, save_target or prepare_ssh.
    Call this whenever the user mentions remote/SSH/connection/host/server keywords or asks to operate on a remote machine.
    Project targets come from the current project's inventory; shared targets require explicit scope=global and use the MCP user's shared inventory, with no fallback.
    Temporary targets use their returned tmp: session_id and project scope; they are not persistent and expire after 30 minutes or earlier on close/disconnect.
    Each command uses a separate shell chosen from the connection's detected shell: POSIX sh for posix, PowerShell for powershell, cmd for cmd (unknown falls back to POSIX sh).
    The result includes shell and shell_path; write subsequent commands in that shell's syntax.
    cwd must be a remote absolute path or start with ~/; timeout_s is 1 to 300 seconds.
    Check status, exit_code and truncation flags. Verify remote state after disconnect or unknown status before retrying.

    Args:
        ctx: MCP tool context.
        ip: Target IP literal.
        command: Remote shell command to execute.
        session_id: Session ID returned by another tool; allocated when omitted.
        user: Optional SSH user filter for target selection.
        port: Optional SSH port filter for target selection.
        cwd: Optional remote working directory override.
        timeout_s: Timeout in seconds (1-300).
        scope: Inventory or temporary scope ("project" by default).

    Returns:
        Execution result from the broker, or guidance when unconfigured.
    """
    check_scope(scope)
    token = None
    if session_id and session_id.startswith("tmp:"):
        # Temporary sessions resolve their target from the in-memory grant only.
        if scope != "project":
            raise ValueError("Temporary sessions cannot use the shared inventory")
        lease = temporary.lookup(session_id, client_id(ctx), thread_id(ctx))
        target = Inventory(targets=[lease.grant.target]).select(ip, user, port)
        token = lease.grant.token
    else:
        # Persistent scopes require a configured inventory; otherwise guide setup.
        if scope == "project" and not project_only and not await project_configured():
            return guidance()
        target = (await Inventory.read(project, scope)).select(ip, user, port)
    req = Request(
        project=str(project),
        client_id=client_id(ctx),
        target=target,
        token=token,
        target_scope=scope,
        command=command,
        cwd=cwd,
        session_id=current_id(ctx) if session_id is None else session_id,
        timeout_s=timeout_s,
    )
    return await send(req)


async def send(req: Request | SessionControl) -> dict[str, object]:
    """Send a request or session control to the broker and return its response.

    Args:
        req: Validated request or session control message.

    Returns:
        Broker response merged with client_id and session_id.

    Raises:
        ConnectionError: If the pool cannot be started/reached or disconnects.
        RuntimeError: If the broker returns an error or communication times out.
    """
    try:
        reader, writer = await open_pool()
    except TimeoutError as exc:
        raise ConnectionError("Pool startup or connection timed out; command not sent") from exc
    try:
        # Requests need extra time beyond the command timeout for connect/cleanup.
        async with asyncio.timeout(
            req.timeout_s + 150 if isinstance(req, Request) else 30
        ):
            # Fixed projects remain compatible with a pool running before upgrade.
            exclude: set[str] = set()
            if isinstance(req, Request):
                if req.token is None:
                    exclude.add("token")
                if req.target_scope == "project":
                    exclude.add("target_scope")
            writer.write(req.model_dump_json(exclude=exclude).encode() + b"\n")
            await writer.drain()
            raw = await reader.readline()
        if not raw:
            raise ConnectionError("Pool disconnected; remote state unknown. Do not retry automatically")
        result: dict[str, object] = json.loads(raw)
        # Broker-level failures are encoded as {"error": ...} without a status.
        if "error" in result and "status" not in result:
            raise RuntimeError(str(result["error"]))
        return {"client_id": req.client_id, "session_id": req.session_id, **result}
    except (TimeoutError, OSError) as exc:
        raise RuntimeError("Pool communication failed; remote state unknown. Do not retry automatically") from exc
    finally:
        writer.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    location = parser.add_mutually_exclusive_group()
    location.add_argument("--project", type=Path)
    location.add_argument("--workspace", type=Path)
    # --approval is accepted only for compatibility with existing registrations.
    parser.add_argument("--approval", choices=["windows"], help="Compatibility flag; no dialog is shown anymore")
    parser.add_argument("--allow-direct-authorization", action="store_true", help="Expose direct temporary authorization without a confirmation dialog")
    args = parser.parse_args()
    # Resolve the working directory once; strict --project disables temporary setup.
    project = (args.project or args.workspace or Path.cwd()).resolve(strict=True)
    project_only = args.project is not None
    direct_authorization_enabled = args.allow_direct_authorization
    # prepare_ssh is only exposed when temporary authorization is allowed.
    if not project_only:
        mcp.add_tool(prepare_ssh)
        if direct_authorization_enabled:
            mcp.add_tool(authorize_ssh_direct)
    logging.getLogger("mcp").setLevel(logging.WARNING)
    mcp.run(transport="stdio")
