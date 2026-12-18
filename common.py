"""Shared models, limits and inventory validation for ssh_pool."""

import asyncio
import hashlib
import ipaddress
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Installation root: used to locate pool.toml, ssh_config and sibling modules.
ROOT = Path(__file__).resolve().parent
# Short hash of ROOT so separate installations use separate Unix sockets.
INSTANCE = hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:12]
# Private per-user runtime directory holding the broker socket and lock file.
RUNTIME = Path(f"/tmp/ssh-pool-{os.getuid()}-{INSTANCE}")
# Unix domain socket the broker listens on; never a TCP port.
SOCKET = RUNTIME / "pool.sock"
# Project-scoped inventory path relative to a project root.
TARGETS = ".ssh-pool/targets.toml"
# Shared inventory path relative to the user's home directory.
SHARED_TARGETS = ".ssh-pool/shared.toml"
# Supported inventory scopes: per-project or cross-project for the current user.
TargetScope = Literal["project", "global"]
# Legacy inventory path migrated to TARGETS on upgrade.
LEGACY_TARGETS = ".codex/ssh-targets.toml"
# Maximum accepted inventory file size (1 MiB) to bound memory use.
INVENTORY_LIMIT = 1024 * 1024
# Maximum lifetime of a temporary authorization in seconds (30 minutes).
TEMPORARY_SECONDS = 1800


def has_inventory(project: Path) -> bool:
    """Return whether project has a current or legacy target inventory.

    Args:
        project: Resolved project root directory.

    Returns:
        True when either the new or legacy inventory path exists, including
        symlinks or a symlinked parent directory.
    """
    for name in (TARGETS, LEGACY_TARGETS):
        path = project / name
        # Treat dangling symlinks and symlinked directories as existing entries.
        if path.exists() or path.is_symlink() or path.parent.is_symlink():
            return True
    return False


def inventory_stamp(project: Path) -> tuple[tuple[int, int, int, int] | None, ...]:
    """Capture directory metadata to detect inventory changes after authorization.

    Args:
        project: Resolved project root directory.

    Returns:
        A tuple of (device, inode, mtime_ns, ctime_ns) for the project root,
        `.ssh-pool` and `.codex`; None entries represent missing directories.
    """
    # Invalidate grants when inventory directories change, including creation followed by deletion.
    result = []
    for path in (project, project / '.ssh-pool', project / '.codex'):
        try:
            info = path.stat()
        except FileNotFoundError:
            # Missing directory is represented explicitly so later creation changes the stamp.
            result.append(None)
            continue
        result.append((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(result)


class StrictModel(BaseModel):
    """Base model rejecting extra fields and coercion."""

    # Forbid unknown keys and implicit type conversion; instances are immutable.
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Target(StrictModel):
    """Validated SSH address, account, port and optional initial directory."""

    # IPv4 or IPv6 literal stored in normalized form.
    ip: str
    # POSIX-style account name; avoids option injection and shell-like characters.
    user: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$")
    # TCP port, defaulting to standard SSH port 22.
    port: int = Field(default=22, ge=1, le=65535)
    # Optional remote directory: absolute path or path starting with "~/".
    cwd: str | None = None

    @field_validator("ip")
    @classmethod
    def normalize(cls, value: str) -> str:
        """Normalize an IP literal and reject scoped IPv6 addresses.

        Args:
            value: Raw IP string supplied by configuration or tool input.

        Returns:
            Canonical IP string; IPv4-mapped IPv6 addresses collapse to IPv4.

        Raises:
            ValueError: If the value is not an IP literal or has a scope ID.
        """
        # Scope IDs (fe80::1%eth0) are host-local and not valid connection keys.
        if "%" in value:
            raise ValueError("Scoped IPv6 addresses are not supported")
        addr = ipaddress.ip_address(value)
        # Normalize ::ffff:a.b.c.d to a.b.c.d so equivalent targets share a key.
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(addr)

    @field_validator("cwd")
    @classmethod
    def directory(cls, value: str | None) -> str | None:
        """Validate an optional absolute remote directory or ~/ path.

        Args:
            value: Directory string or None.

        Returns:
            The unchanged directory string or None.

        Raises:
            ValueError: If the path is relative, contains control characters
                or exceeds the length limit.
        """
        # Reject relative paths, control characters (including NUL/newlines) and oversized values.
        if value is not None and (
            not value.startswith(("/", "~/"))
            or re.search(r"[\x00-\x1f]", value)
            or len(value) > 4096
        ):
            raise ValueError("cwd must be an absolute remote path or start with ~/")
        return value


class Inventory(StrictModel):
    """Collection of configured targets for one project or shared scope."""

    # At least one target is required so an empty inventory is treated as absent.
    targets: list[Target] = Field(min_length=1)

    @classmethod
    def load(cls, project: Path, scope: TargetScope = "project") -> Self:
        """Load and validate the configuration from disk.

        Args:
            project: Project root used for project scope and legacy fallback.
            scope: "project" or "global" inventory to read.

        Returns:
            Validated Inventory instance.

        Raises:
            ValueError: If the file is a symlink, non-regular, oversized or invalid.
        """
        path = Path.home() / SHARED_TARGETS if scope == "global" else project / TARGETS
        # Project scope falls back to the legacy path when the new inventory is absent.
        if scope == "project" and not path.exists() and not path.is_symlink():
            path = project / LEGACY_TARGETS
        # Refuse symlinks (including a symlinked parent) and non-regular files.
        if path.parent.is_symlink() or not path.is_file() or path.is_symlink():
            raise ValueError(f"The target inventory must be a regular file: {path}")
        # O_NOFOLLOW and O_NONBLOCK prevent symlink races and blocking on FIFOs.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as source:
            # Recheck the opened descriptor to close the TOCTOU window.
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("The target inventory is not a regular file")
            # Read one byte beyond the limit to distinguish exactly-at-limit files.
            raw = source.read(INVENTORY_LIMIT + 1)
        if len(raw) > INVENTORY_LIMIT:
            raise ValueError("The target inventory exceeds 1 MiB")
        return cls.model_validate(tomllib.loads(raw.decode()))

    @classmethod
    async def read(cls, project: Path, scope: TargetScope = "project") -> Self:
        """Read and validate the inventory asynchronously for the requested scope.

        Args:
            project: Project root used for project scope.
            scope: "project" or "global" inventory to read.

        Returns:
            Validated Inventory instance.

        Raises:
            TimeoutError: If reading takes longer than 3 seconds.
        """
        # Move blocking file I/O off the event loop with a hard timeout.
        async with asyncio.timeout(3):
            return await asyncio.to_thread(cls.load, project, scope)

    def select(self, ip: str, user: str | None, port: int | None) -> Target:
        """Return the unique matching target for IP and optional user and port.

        Args:
            ip: IP literal to normalize and match.
            user: Optional SSH user filter.
            port: Optional SSH port filter.

        Returns:
            The single matching Target.

        Raises:
            ValueError: If no target matches or more than one target matches.
        """
        address = Target.normalize(ip)
        matches = [
            t
            for t in self.targets
            if t.ip == address
            and (user is None or t.user == user)
            and (port is None or t.port == port)
        ]
        # Ambiguous selections are rejected so callers must specify user/port explicitly.
        if len(matches) != 1:
            raise ValueError("Target missing or ambiguous; call list_targets and specify user and port")
        return matches[0]


class SessionRef(StrictModel):
    """Identify a session by its project, client and session ID."""

    # Resolved project root path; scopes connection reuse and session lookups.
    project: str
    # MCP client name from the handshake; defaults to "legacy" for old payloads.
    client_id: str = Field(default="legacy", min_length=1, max_length=256)
    # Chat/session identifier; constrained to a safe charset or hashed by the validator.
    session_id: str = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")

    @field_validator("session_id", mode="before")
    @classmethod
    def normalize_id(cls, value: str) -> str:
        """Preserve valid IDs and hash long or unsupported thread IDs.

        Args:
            value: Raw session ID, typically an MCP threadId.

        Returns:
            The original ID when valid, otherwise a stable "thread:<sha256>" digest.
        """
        # Hash IDs containing spaces, slashes or exceeding 128 characters for stable reuse.
        if (
            isinstance(value, str)
            and value
            and not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value)
        ):
            return "thread:" + hashlib.sha256(value.encode()).hexdigest()
        return value

    @property
    def scope(self) -> tuple[str, str, str]:
        """Return the project, client and session tuple used for scheduling.

        Returns:
            Tuple of (project, client_id, session_id).
        """
        return self.project, self.client_id, self.session_id


class SessionControl(SessionRef):
    """Request session status or closure within a project and client."""

    # "status" inspects counts without side effects; "close" releases idle connections.
    action: Literal["status", "close"]


class TemporaryGrant(SessionRef):
    """Associate a session with one target and an in-memory authorization token."""

    # Target authorized by the temporary grant.
    target: Target
    # Random 256-bit hex token verified against ssh_exec requests; hidden from repr.
    token: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class Request(SessionRef):
    """Describe one remote command and its target, scope and timeout."""

    # Target selected from the inventory or temporary grant.
    target: Target
    # Inventory scope used to revalidate the target before execution.
    target_scope: TargetScope = "project"
    # Optional temporary authorization token; None for persistent inventory targets.
    token: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", repr=False)
    # Remote shell command; non-empty and bounded in size.
    command: str = Field(min_length=1, max_length=32768)
    # Optional per-command remote working directory override.
    cwd: str | None
    # Command timeout in seconds, including output reads.
    timeout_s: int = Field(ge=1, le=300)

    async def verify_target(self) -> None:
        """Ensure the requested target still exists in its selected inventory.

        Raises:
            ValueError: If the inventory changed and no longer contains the target.
        """
        project = Path(self.project)
        inventory = await Inventory.read(project, self.target_scope)
        # Reject requests based on stale target parameters after an inventory edit.
        if self.target not in inventory.targets:
            raise ValueError("The project or target changed; query again")

    @field_validator("command")
    @classmethod
    def check_command(cls, value: str) -> str:
        """Reject blank commands and NUL bytes.

        Args:
            value: Raw command string.

        Returns:
            The validated command string.

        Raises:
            ValueError: If the command is blank or contains NUL.
        """
        if not value.strip() or "\x00" in value:
            raise ValueError("Command must not be empty or contain NUL")
        return value

    @field_validator("cwd")
    @classmethod
    def directory(cls, value: str | None) -> str | None:
        """Validate an optional absolute remote directory or ~/ path.

        Args:
            value: Directory override or None.

        Returns:
            Validated directory or None.
        """
        # Reuse Target's directory validation rules.
        return Target.directory(value)

    @property
    def key(self) -> tuple[str, str, str, str, str, int]:
        """Return the connection reuse key including scope and target identity.

        Returns:
            Tuple of (project, client_id, session_id, ip, user, port).
        """
        t = self.target
        return (*self.scope, t.ip, t.user, t.port)


class Limits(StrictModel):
    """Validate connection, request, queue and idle limits."""

    # Global maximum number of live SSH master connections across all IPs.
    max_connections: int = Field(default=32, ge=1, le=512)
    # Global maximum number of concurrently handled requests and status queries.
    max_requests: int = Field(default=128, ge=2, le=2048)
    # Maximum SSH master connections per target IP.
    max_per_ip: int = Field(ge=1, le=64)
    # Idle seconds before an unused healthy master connection is retired.
    idle_s: int = Field(ge=1, le=86400)
    # Maximum seconds a request may wait for a connection slot.
    queue_s: int = Field(ge=1, le=120)
    # Maximum number of waiting requests per IP.
    max_waiting: int = Field(ge=1, le=1000)

    @classmethod
    def load(cls) -> Self:
        """Load and validate the configuration from disk.

        Returns:
            Limits parsed from pool.toml beside this module.

        Raises:
            OSError: If pool.toml cannot be opened.
            ValidationError: If a value is missing or out of range.
        """
        with (ROOT / "pool.toml").open("rb") as source:
            return cls.model_validate(tomllib.load(source))
