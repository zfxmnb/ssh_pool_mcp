"""Project initialization wizard and atomic configuration migration."""

from __future__ import annotations

import argparse
import fcntl
import os
import stat
import sys
import tempfile
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING, TypeVar

from agents import CLIENTS, detected, parse_agents, project_files, read, toml_block

if TYPE_CHECKING:
    from common import Target, TargetScope


def stage(path: Path, data: bytes, mode: int) -> Path:
    """Write data to a temporary file beside path with the requested mode; return its path.

    Args:
        path: Destination path whose parent directory hosts the temporary file.
        data: Raw bytes to stage.
        mode: File permission bits applied to the staged file.

    Returns:
        Path to the staged temporary file.

    Raises:
        OSError: If writing or setting permissions fails; the temp file is removed.
    """
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), mode)
        except BaseException:
            # Do not leave a partial temp file behind on write/permission failure.
            temp.unlink(missing_ok=True)
            raise
    return temp


def apply_changes(
    changes: dict[Path, str], legacy: Path | None, *, executable: Path | None = None,
    cancelled: threading.Event | None = None,
    expected: dict[Path, str] | None = None,
) -> None:
    """Stage and atomically replace configuration files, rolling back committed changes on failure.

    Args:
        changes: Mapping of destination path to new text content.
        legacy: Optional legacy file deleted only after all writes succeed.
        executable: Optional path written with executable permissions (0700).
        cancelled: Optional event polled before each commit to abort safely.
        expected: Optional pre-write snapshot used to detect concurrent edits.

    Raises:
        RuntimeError: If the cancelled event becomes set before a commit.
        ValueError: If a destination changed since expected was captured.
        OSError: If rollback itself is incomplete.
    """
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    # Directories created during staging, removed again if empty on failure.
    created = []
    # Paths already atomically replaced, restored in reverse order on failure.
    committed = []
    try:
        # Stage files beside their destinations and retain permissions and rollback copies.
        for path, content in changes.items():
            missing = []
            # Collect missing ancestor directories from the destination upward.
            for parent in path.parents:
                if parent.exists():
                    break
                missing.append(parent)
            # Create missing directories top-down with restrictive permissions.
            for parent in reversed(missing):
                parent.mkdir(mode=0o700)
                created.append(parent)
            mode = 0o600
            if path.exists():
                # Preserve existing permissions and keep a backup copy for rollback.
                mode = stat.S_IMODE(path.stat().st_mode)
                backups[path] = stage(path, path.read_bytes(), mode)
            staged[path] = stage(
                path, content.encode(), 0o700 if path == executable else mode
            )
        for path, temp in staged.items():
            if cancelled and cancelled.is_set():
                raise RuntimeError("Configuration write canceled")
            # Detect concurrent edits between planning and commit.
            if expected is not None and read(path) != expected[path]:
                raise ValueError(f"Configuration changed by another process; retry: {path}")
            # Atomic replace within the same directory.
            temp.replace(path)
            committed.append(path)
        if legacy is not None:
            # Delete the migrated legacy file only after every new file is committed.
            legacy.unlink()
    except BaseException as exc:
        failed = []
        # Restore committed files in reverse order using their backups.
        for path in reversed(committed):
            backup = backups.pop(path, None)
            try:
                if expected is not None and read(path) != changes[path]:
                    # Do not overwrite a file another process changed after our write.
                    failed.append(f"{path} was modified by another process (backup {backup})")
                    continue
                if backup is None:
                    # File did not exist before; remove the newly created one.
                    path.unlink(missing_ok=True)
                else:
                    backup.replace(path)
            except OSError as error:
                failed.append(f"{path} (backup {backup}): {error}")
        if failed:
            raise OSError("Configuration rollback incomplete: " + ", ".join(failed)) from exc
        raise
    finally:
        # Remove leftover backups and staged temp files.
        for file in (*backups.values(), *staged.values()):
            file.unlink(missing_ok=True)
        # Remove directories created for this operation if they are still empty.
        for directory in reversed(created):
            if not any(directory.iterdir()):
                directory.rmdir()


def setup(project: Path, target: Target | None, agents: list[str] | None) -> None:
    """Save a target and optional agent registration for the project.

    Args:
        project: Resolved project root directory.
        target: Target to add, or None to only migrate/upgrade existing state.
        agents: Clients to register, or None for inventory-only changes.
    """
    count, _ = save_inventory(project, target, agents)
    print(f"Configured {project} with {count} targets; not connected.")
    if agents is not None:
        print(f"Clients: {', '.join(agents)}")


def save_inventory(
    project: Path,
    target: Target | None,
    agents: list[str] | None = None,
    *,
    scope: TargetScope = "project",
    cancelled: threading.Event | None = None,
) -> tuple[int, bool]:
    """Lock the project and save a target; scope selects project or shared inventory.

    Args:
        project: Project root for project scope; ignored for global scope.
        target: Target to add, or None for upgrade-only operations.
        agents: Client names to update, or None to leave client config alone.
        scope: "project" or "global" inventory target.
        cancelled: Optional event checked while waiting and before writing.

    Returns:
        Tuple of (resulting target count, whether the inventory text changed).

    Raises:
        ValueError: If agents are requested with global scope or inventory is invalid.
        TimeoutError: If the project lock cannot be acquired within 5 seconds.
        RuntimeError: If cancelled before the write begins.
    """
    if scope == "global":
        if agents is not None:
            raise ValueError("Shared inventory cannot modify client configuration")
        # Shared inventory always lives under the user's home directory.
        project = Path.home()
    # Lock the project directory to serialize inventory reads and writes.
    fd = os.open(project, os.O_RDONLY | os.O_DIRECTORY)
    try:
        deadline = monotonic() + 5
        while True:
            if cancelled and cancelled.is_set():
                raise RuntimeError("Configuration write canceled")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                # Poll until the other writer releases the lock or the deadline expires.
                if monotonic() >= deadline:
                    raise TimeoutError("Another process is writing project configuration; try again") from exc
                sleep(0.05)
        return write_project(project, target, agents, scope, cancelled)
    finally:
        os.close(fd)


def write_project(
    project: Path, target: Target | None, agents: list[str] | None, scope: TargetScope,
    cancelled: threading.Event | None = None,
) -> tuple[int, bool]:
    """Validate and write the target inventory and optional agent configuration.

    Args:
        project: Project root or home directory for global scope.
        target: Target to add, or None for upgrade-only operations.
        agents: Clients to register, or None for inventory-only changes.
        scope: "project" or "global" inventory target.
        cancelled: Optional event checked before applying changes.

    Returns:
        Tuple of (target count, whether the inventory text changed).

    Raises:
        ValueError: If inventories conflict, input is invalid or write is unsafe.
        RuntimeError: If cancelled before applying changes.
    """
    from common import (
        INVENTORY_LIMIT,
        LEGACY_TARGETS,
        SHARED_TARGETS,
        TARGETS,
        Inventory,
    )

    inventory = project / (SHARED_TARGETS if scope == "global" else TARGETS)
    legacy = project / LEGACY_TARGETS
    # Legacy paths are project-only; refuse symlinks and oversized files before reading.
    if scope == "project" and legacy.is_symlink():
        raise ValueError("Legacy target inventory must not be a symlink")
    if inventory.is_file() and inventory.stat().st_size > INVENTORY_LIMIT:
        raise ValueError("Target inventory exceeds 1 MiB")
    original = read(inventory)
    migrate = scope == "project" and legacy.exists()
    # Both inventories may exist during upgrade, but they must agree.
    if migrate and inventory.exists() and read(legacy) != original:
        raise ValueError("Old and new inventories differ; inspect before migrating")
    text = read(legacy) if migrate else original
    # Upgrading requires an existing inventory; creating can start from empty text.
    if target is None and not text.strip():
        raise ValueError("No existing inventory found; cannot upgrade")
    if target is not None:
        current = (
            Inventory.model_validate(tomllib.loads(text)).targets
            if text.strip()
            else []
        )
        for old in current:
            # Same IP/user/port identifies the same target; only an identical record is a no-op.
            if (old.ip, old.user, old.port) == (target.ip, target.user, target.port):
                if old != target:
                    raise ValueError("Target exists; edit cwd in the inventory directly")
                break
        else:
            # Append a new [[targets]] table, omitting unset optional fields.
            text += toml_block("[[targets]]", target.model_dump(exclude_none=True))
    if len(text.encode()) > INVENTORY_LIMIT:
        raise ValueError("Target inventory exceeds 1 MiB")
    # Validate the final TOML before any file is touched.
    validated = Inventory.model_validate(tomllib.loads(text))

    # Validate client configuration before writing any changes.
    changes = {} if agents is None else project_files(project, agents)
    if text != original:
        changes[inventory] = text
    if cancelled and cancelled.is_set():
        raise RuntimeError("Configuration write canceled")
    apply_changes(changes, legacy if migrate else None, cancelled=cancelled)
    return len(validated.targets), text != original


T = TypeVar("T")


def prompt(label: str, parse: Callable[[str], T], hint: str) -> T:
    """Repeat a prompt until parse accepts the input, then return its result.

    Args:
        label: Prompt text shown before the colon.
        parse: Validator/converter for the stripped input.
        hint: Error message printed when parse rejects the input.

    Returns:
        The value returned by parse.
    """
    while True:
        value = input(f"{label}: ").strip()
        try:
            return parse(value)
        except (ValueError, OSError):
            print(hint, file=sys.stderr)


def project_dir(value: str) -> Path:
    """Resolve value to an existing project directory.

    Args:
        value: User-supplied directory path (may contain ~).

    Returns:
        Resolved absolute directory path.

    Raises:
        ValueError: If the path cannot be resolved or is not a directory.
    """
    try:
        path = Path(value).expanduser().resolve()
    except RuntimeError as exc:
        raise ValueError(f"Cannot resolve project directory: {value}") from exc
    if not path.is_dir():
        raise ValueError(f"Local project directory does not exist: {path}")
    return path


def default_dir(ip: str) -> Path:
    """Create and resolve the default project directory for ip.

    Args:
        ip: Normalized target IP used as the directory name.

    Returns:
        Resolved ./targets/<ip> directory path.

    Raises:
        ValueError: If the default directory or its parent is a symlink.
    """
    project = Path("targets") / ip
    if project.parent.is_symlink() or project.is_symlink():
        raise ValueError(f"Default project directory must not be a symlink: {project}")
    project.mkdir(mode=0o700, parents=True, exist_ok=True)
    return project.resolve(strict=True)


def prompt_target(args: argparse.Namespace, ip: str) -> Target:
    """Collect missing SSH target fields and return a validated target.

    Args:
        args: Parsed arguments supplying optional user, port and cwd values.
        ip: Already validated target IP.

    Returns:
        Validated Target with defaults root, 22 and ~/ for missing fields.
    """
    from common import Target

    # Prompt only for fields not supplied on the command line; blank input uses defaults.
    user = (
        Target(ip=ip, user=args.user).user
        if args.user is not None
        else prompt(
            "SSH user [root]",
            lambda value: Target(ip=ip, user=value or "root").user,
            "Enter a valid SSH user, such as agent",
        )
    )
    port = (
        args.port
        if args.port is not None
        else prompt(
            "SSH port [22]",
            lambda value: Target(ip=ip, user=user, port=int(value or "22")).port,
            "Port must be an integer from 1 to 65535",
        )
    )
    cwd = (
        args.cwd
        if args.cwd is not None
        else prompt(
            "Remote working directory [~/]",
            lambda value: Target.directory(value or "~/"),
            "Enter an absolute remote path or a path starting with ~/",
        )
    )
    return Target(ip=ip, user=user, port=port, cwd=cwd)


def interactive(args: argparse.Namespace) -> None:
    """Run the interactive project initialization wizard.

    Args:
        args: Parsed arguments; any supplied values become prompt defaults/values.
    """
    from common import Target

    print("SSH Pool MCP project setup (Ctrl+C to cancel)")
    ip = (
        Target.normalize(args.ip)
        if args.ip is not None
        else prompt("Target IP", Target.normalize, "Enter a valid IPv4 or IPv6 address")
    )
    default_project = Path("targets") / ip
    project = (
        project_dir(args.project)
        if args.project is not None
        else prompt(
            f"Local project directory [./{default_project}]",
            lambda value: project_dir(value) if value else default_project,
            "Enter an existing directory or press Enter for the default",
        )
    )
    target = prompt_target(args, ip)
    if args.agents is None:
        # Show numbered clients with detected ones preselected as defaults.
        defaults = detected()
        print("Select clients (detected commands only determine defaults)")
        for i, name in enumerate(CLIENTS, 1):
            print(f"  {i}. [{'x' if name in defaults else ' '}] {name}")
        agents = prompt(
            "Enter comma-separated numbers or names, all, or press Enter for defaults",
            lambda value: parse_agents(value) if value else defaults,
            "Use numbers or names from the list, or all",
        )
    else:
        agents = parse_agents(args.agents)
    print(f"\nLocal project: {project.resolve()}")
    print(f"Clients: {', '.join(agents)}")
    print(f"Remote target: {target.ip}  User: {target.user}  Port: {target.port}")
    print(f"Remote directory: {target.cwd}")
    if input("Write project configuration and client instructions? [y/N] ").strip().lower() in {"y", "yes"}:
        # Create the default ./targets/<ip> directory only after confirmation.
        if project == default_project:
            project = default_dir(ip)
        setup(project.resolve(strict=True), target, agents)
    else:
        print("Canceled; no files written.")


def main() -> None:
    """Parse initialization arguments and execute the selected workflow."""
    from common import Target

    parser = argparse.ArgumentParser(description="Run the wizard without arguments, or use --ip and --agents to create a project.")
    parser.add_argument("project", nargs="?")
    parser.add_argument("--ip")
    parser.add_argument("--user")
    parser.add_argument("--port", type=int)
    parser.add_argument("--cwd")
    parser.add_argument("--agents", help="Comma-separated client names, or all")
    parser.add_argument("--upgrade", action="store_true", help="Upgrade a project using its existing inventory")
    args = parser.parse_args()
    try:
        agents = parse_agents(args.agents) if args.agents is not None else None
        if args.upgrade:
            # Upgrade migrates existing inventory and guides without adding a host.
            if not args.project or any(
                x is not None for x in (args.ip, args.user, args.port, args.cwd)
            ):
                parser.error("--upgrade requires a project path and cannot be combined with host options")
            setup(project_dir(args.project), None, agents or detected())
            return
        if args.agents is not None and args.ip is not None:
            # Non-interactive creation with enough fields; fill documented defaults.
            args.user = args.user if args.user is not None else "root"
            args.cwd = args.cwd if args.cwd is not None else "~/"
        elif None in (args.project, args.ip, args.user):
            # Missing required fields falls back to the interactive wizard.
            interactive(args)
            return
        target = Target(
            ip=args.ip,
            user=args.user,
            port=22 if args.port is None else args.port,
            cwd=args.cwd,
        )
        project = (
            project_dir(args.project)
            if args.project is not None
            else default_dir(target.ip)
        )
        setup(project, target, agents or ["codex"])
    except (EOFError, KeyboardInterrupt):
        parser.exit(130, "\nInitialization canceled.\n")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
