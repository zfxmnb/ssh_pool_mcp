"""Bootstrap installation with the standard library and use a scoped virtual environment."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

if __name__ == "__main__" and sys.platform == "win32":
    sys.exit("Windows native installation is not supported. This project requires macOS and Unix-specific SSH features; see README.md.")

from agents import CLIENTS, ROOT, detected, parse_agents, read, registration
from init_project import apply_changes, project_dir

# User-level configuration path for each supported client (relative to home).
GLOBAL_CLIENTS = {
    "codex": ".codex/config.toml",
    "claude": ".claude.json",
    "cursor": ".cursor/mcp.json",
    "gemini": ".gemini/settings.json",
    "copilot": ".copilot/mcp-config.json",
    "opencode": ".config/opencode/opencode.json",
    "antigravity": ".gemini/config/mcp_config.json",
}
# Files copied into a standalone runtime directory (source files, not tests/docs).
FILES = (
    "agents.py",
    "broker.py",
    "common.py",
    "connection.py",
    "pool.py",
    "server.py",
    "ssh_guard.py",
    "temporary.py",
    "pool.toml",
    "requirements.txt",
    "ssh_config",
)


def checked_path(base: Path, relative: str) -> Path:
    """Resolve a path below base while rejecting symlink components.

    Args:
        base: Trusted root directory.
        relative: Relative path to join below base.

    Returns:
        Path below base with no symlink components.

    Raises:
        ValueError: If any component is a symlink.
    """
    path = base
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink():
            raise ValueError(f"Installation paths must not contain symlinks: {path}")
    return path


def launcher_path(base: Path, local: bool) -> Path:
    """Return the launcher path for the chosen installation scope.

    Args:
        base: Project root (local) or home directory (global).
        local: True for project-local installation.

    Returns:
        Checked path to the ssh-pool launcher script.
    """
    return checked_path(base, ".ssh-pool/ssh-pool" if local else ".local/bin/ssh-pool")


# Replace only recognized old versions; inspect modified scripts manually.
# Keys are script names; values are SHA-256 digests of previously shipped contents.
UPGRADABLE = {
    "init_project.py": {
        "b5f2c0b7decb70fbb611a634405e4733509a295acc22dc02d89bab62f4e466e7",
        "29a075a89239571c3d22c636e14ff8c4a4079e916081810d9dda99a4b1fa7125",
    },
    "common.py": {"d985edc5c0690d19f291e641fd8297741e419667b748ab121a621aa6dcfa0d16"},
    "server.py": {"68eb5c4651aa0773344548a2aed731f53fb04b17a283b6d44998656517f002d0"},
    "temporary.py": {
        "732847bea6c77b423a3543b1819907785700b3ee41d1773efc73c11867f5bd62"
    },
}


def script_changes(runtime: Path, launcher: Path) -> dict[Path, str]:
    """Build launcher and compatible script updates for the runtime.

    Args:
        runtime: Standalone runtime directory.
        launcher: Path of the ssh-pool launcher command.

    Returns:
        Mapping of paths to new file contents.

    Raises:
        ValueError: If the launcher conflicts or an existing script is unknown/modified.
    """
    # Launcher runs the runtime's isolated interpreter without environment/user site.
    command = shlex.join(
        [str(runtime / ".venv/bin/python"), "-E", "-s", "-B", str(runtime / "cli.py")]
    )
    script = f'#!/bin/sh\nexec {command} "$@"\n'
    changes: dict[Path, str] = {}
    # Never overwrite a different existing command at the launcher path.
    if launcher.exists() and read(launcher) != script:
        raise ValueError(f"A command already exists; refusing to overwrite: {launcher}")
    if not os.access(launcher, os.X_OK):
        changes[launcher] = script
    for name in (*UPGRADABLE, "cli.py"):
        path = runtime / name
        # During fresh standalone install, only copy files present in the package.
        if name in FILES and not path.exists():
            continue
        source = read(ROOT / name)
        if not source:
            raise ValueError(f"Installation package is missing {name}")
        if path.exists():
            original = read(path)
            if original == source:
                continue
            # Only upgrade scripts whose content matches a known previous release.
            if hashlib.sha256(original.encode()).hexdigest() not in UPGRADABLE.get(
                name, set()
            ):
                raise ValueError(f"Existing script differs; inspect it first: {path}")
        changes[path] = source
    return changes


def server_args(runtime: Path, base: Path, local: bool) -> list[str]:
    """Build server arguments for user or workspace scope.

    Args:
        runtime: Runtime directory containing server.py.
        base: Project root for local scope.
        local: Whether the installation is project-local.

    Returns:
        Argument list beginning with the server script path.
    """
    args = [str(runtime / "server.py")]
    if local:
        # --workspace binds the project while still allowing temporary setup.
        args.extend(["--workspace", str(base)])
    return args


def native_commands(
    base: Path, local: bool, agents: list[str]
) -> dict[Path, list[str]]:
    """Return available client-native registration commands by config path.

    Args:
        base: Project root or home directory.
        local: Whether the installation is project-local.
        agents: Selected client names.

    Returns:
        Mapping of client config path to the full CLI command to execute.

    Raises:
        ValueError: If a selected client uses a custom config dir that native
            CLI commands would not target.
    """
    scope = "project" if local else "user"
    # Native CLIs supported for both scopes.
    commands = {
        "claude": [
            "claude",
            "mcp",
            "add",
            "--scope",
            scope,
            "--transport",
            "stdio",
            "ssh_pool",
            "--",
        ],
        "gemini": ["gemini", "mcp", "add", "--scope", scope, "ssh_pool"],
    }
    if not local:
        # Detect custom config-dir overrides that would make native CLI writes diverge.
        for agent, variable, default in (
            ("codex", "CODEX_HOME", base / ".codex"),
            ("claude", "CLAUDE_CONFIG_DIR", base / ".claude"),
            ("copilot", "COPILOT_HOME", base / ".copilot"),
            ("gemini", "GEMINI_CLI_HOME", base),
        ):
            override = os.environ.get(variable)
            if (
                agent in agents
                and override
                and Path(override).expanduser().resolve() != default
            ):
                raise ValueError(f"{variable} points to a custom configuration directory; register manually as described in the README")
        # User-scoped commands for the remaining clients.
        commands.update(
            {
                "codex": ["codex", "mcp", "add", "ssh_pool", "--"],
                "copilot": ["copilot", "mcp", "add", "ssh_pool", "--"],
                "antigravity": ["agy", "mcp", "add", "ssh_pool", "--"],
            }
        )
    clients = CLIENTS if local else GLOBAL_CLIENTS
    # Launch command points to the source .venv interpreter and server.py.
    launch = [str(ROOT / ".venv/bin/python"), *server_args(ROOT, base, local)]
    result = {}
    for agent in agents:
        command = commands.get(agent)
        # Fall back to config merging when the client CLI is not on PATH.
        if command and shutil.which(command[0]):
            result[base / clients[agent]] = [*command, *launch]
    return result


def source_registered(path: Path, original: str, python: str, args: list[str]) -> bool:
    """Check whether a client already launches this source with the requested arguments.

    Args:
        path: Client configuration path.
        original: Existing file contents.
        python: Expected interpreter path.
        args: Expected server arguments.

    Returns:
        True when ssh_pool already launches the requested command/args.

    Raises:
        ValueError: If the existing ssh_pool entry is explicitly disabled.
    """
    # Native CLIs add defaults; compare launch commands and preserve existing options.
    if not original.strip() or path.name in ("opencode.json", "opencode.jsonc"):
        return False
    if path.suffix == ".toml":
        servers = tomllib.loads(original).get("mcp_servers")
    else:
        data = json.loads(original)
        servers = data.get("mcpServers") if isinstance(data, dict) else None
    entry = servers.get("ssh_pool") if isinstance(servers, dict) else None
    # Different command or args mean this registration was not created by this source.
    if (
        not isinstance(entry, dict)
        or entry.get("command") != python
        or entry.get("args") != args
    ):
        return False
    if entry.get("disabled") or entry.get("enabled") is False:
        raise ValueError(f"{path} has ssh_pool disabled; check the client configuration")
    return True


def plan(
    base: Path, local: bool, agents: list[str], *, source: bool = False
) -> tuple[Path, dict[Path, str]]:
    """Return the runtime and configuration changes for the selected scope and clients.

    Args:
        base: Project root (local) or home directory (global).
        local: Whether the installation is project-local.
        agents: Selected client names.
        source: True to use the current source directory instead of a standalone copy.

    Returns:
        Tuple of (runtime directory, mapping of paths to new file contents).

    Raises:
        ValueError: On unsafe directories, symlinks, conflicts or invalid configs.
    """
    # Installing into home or filesystem root would make the project ambiguous.
    if local and base in (Path.home().resolve(), Path(base.anchor)):
        raise ValueError("Local installation requires a project directory, not the home or root directory")
    runtime = (
        ROOT
        if source
        else checked_path(
            base, ".ssh-pool/runtime" if local else ".local/share/ssh-pool-mcp"
        )
    )
    # Existing standalone directories must have our marker to be safe to reuse.
    if (
        not source
        and runtime.exists()
        and read(runtime / ".installed") != "ssh_pool_v1\n"
    ):
        raise ValueError(f"Directory already in use; refusing to overwrite: {runtime}")
    python = str(runtime / ".venv/bin/python")
    args = server_args(runtime, base, local)
    clients = CLIENTS if local else GLOBAL_CLIENTS
    changes = {} if source else script_changes(runtime, launcher_path(base, local))
    # Deduplicate configs shared by multiple clients (Claude/Copilot share .mcp.json).
    for relative in dict.fromkeys(clients[name] for name in agents):
        path = checked_path(base, relative)
        # Respect an existing opencode.jsonc and reject having both files.
        if path.name == "opencode.json" and path.with_suffix(".jsonc").exists():
            if path.exists():
                raise ValueError(f"Two OpenCode configuration files exist: {path.parent}")
            path = path.with_suffix(".jsonc")
        original = read(path)
        # Source mode skips files whose client CLI already registered this exact launch.
        if source and source_registered(path, original, python, args):
            continue
        updated = registration(path, original, python, args)
        if original != updated:
            changes[path] = updated
    return runtime, changes


def prepare_environment(runtime: Path) -> None:
    """Create or validate the virtual environment and install dependencies.

    Args:
        runtime: Runtime or source directory containing requirements.txt.

    Raises:
        ValueError: If an existing .venv is unusable.
        subprocess.CalledProcessError: If venv creation, pip install or import check fails.
    """
    venv = checked_path(runtime, ".venv")
    python = venv / "bin/python"
    if venv.exists():
        # Reuse an existing venv only when its marker and interpreter exist.
        if not (venv / "pyvenv.cfg").is_file() or not python.is_file():
            raise ValueError(f"Existing directory is not a usable virtual environment: {venv}")
    else:
        subprocess.run([sys.executable, "-I", "-m", "venv", str(venv)], check=True)
    # Verify the interpreter is isolated in a venv and is Python 3.11+.
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            "import sys; sys.exit(0 if sys.prefix != sys.base_prefix and sys.version_info >= (3, 11) else 'A Python 3.11+ virtual environment is required')",
        ],
        check=True,
        timeout=15,
    )
    # Install pinned runtime dependencies without user cache/version checks.
    subprocess.run(
        [
            str(python),
            "-I",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-cache-dir",
            "-q",
            "-r",
            str(runtime / "requirements.txt"),
        ],
        check=True,
    )
    # Smoke test that the server module imports and parses arguments.
    subprocess.run(
        [str(python), "-E", "-s", str(runtime / "server.py"), "--help"],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=30,
    )


def prepare(runtime: Path) -> None:
    """Create or validate the standalone runtime and its dependencies.

    Args:
        runtime: Destination runtime directory.

    Raises:
        ValueError: If existing files differ or the venv is invalid.
        OSError: If copying or environment setup fails.
    """
    python = runtime / ".venv/bin/python"
    if runtime.exists():
        for name in FILES:
            # Upgradable scripts are validated later by script_changes.
            if name in UPGRADABLE and (runtime / name).is_file():
                continue
            # User-editable config files may differ; all other files must match.
            if name not in ("pool.toml", "ssh_config") and read(runtime / name) != read(
                ROOT / name
            ):
                raise ValueError(f"Installed version differs from source; inspect first: {runtime / name}")
        if not python.is_file() or (runtime / ".venv").is_symlink():
            raise ValueError(f"Existing installation lacks a valid virtual environment: {runtime}")
        # Repair missing dependencies and verify the server before registration.
        prepare_environment(runtime)
        return

    runtime.mkdir(mode=0o700, parents=True)
    try:
        # Keep the runtime ignored by Git when installed inside a project.
        (runtime / ".gitignore").write_text("*\n")
        for name in FILES:
            shutil.copyfile(ROOT / name, runtime / name)
        prepare_environment(runtime)
        # Marker written last signals a complete installation.
        (runtime / ".installed").write_text("ssh_pool_v1\n")
    except BaseException:
        # Remove partial runtime so a retry starts cleanly.
        shutil.rmtree(runtime)
        raise


def install(args: argparse.Namespace) -> None:
    """Execute the installation plan for parsed arguments.

    Args:
        args: Parsed command-line options (source, scope, project, agents,
            dry_run, yes).

    Raises:
        ValueError: On invalid options, conflicts or unsafe directories.
        OSError: On filesystem failures.
        subprocess.SubprocessError: If client CLI or dependency installation fails.
    """
    if args.yes or args.dry_run:
        # Non-interactive modes must have all required selections explicit.
        if not args.scope or not args.agents:
            raise ValueError("Non-interactive mode requires --scope local|global and --agents")
    elif not sys.stdin.isatty():
        # Read interactive input from the terminal when stdin is occupied by a curl pipe.
        sys.stdin = open("/dev/tty", encoding="utf-8")
    scope = args.scope or input("Installation scope: 1. current project  2. current user [1]: ").strip() or "1"
    if scope not in ("local", "global", "1", "2"):
        raise ValueError("Installation scope must be 1 or 2")
    local = scope in ("1", "local")
    if not local and args.project is not None:
        raise ValueError("--project is only valid for local installation")
    project = args.project
    if local and project is None and not (args.yes or args.dry_run):
        project = input(f"Project root [{Path.cwd()}]: ").strip()
    # Local scope requires an existing project directory; global uses the home directory.
    base = project_dir(project or ".") if local else Path.home().resolve(strict=True)
    choices = args.agents
    if choices is None:
        defaults = ",".join(detected())
        print("Available clients: " + ", ".join(CLIENTS))
        choices = input(f"Comma-separated clients, or all [{defaults}]: ").strip() or defaults
    agents = parse_agents(choices)
    runtime, changes = plan(base, local, agents, source=args.source)
    # Snapshot existing contents for concurrent-edit detection at commit time.
    originals = {path: read(path) for path in changes}
    if args.source and not local and "codex" in agents:
        # Warn when a pre-existing Codex registration lacks recommended settings.
        codex_path = base / GLOBAL_CLIENTS["codex"]
        if codex_path not in changes and codex_path.exists():
            entry = tomllib.loads(read(codex_path)).get("mcp_servers", {}).get("ssh_pool", {})
            if "tool_timeout_sec" not in entry or "env_vars" not in entry:
                print(f"Existing Codex registration lacks timeout or environment settings; check {codex_path}; see the README.")
    commands = native_commands(base, local, agents) if args.source else {}
    print(f"Scope: {'project' if local else 'user'} {base}\nProgram: {runtime}\nClients: {', '.join(agents)}")
    if args.source:
        print(f"Install dependencies in place: {ROOT / '.venv'}; keep the source directory")
    # Preview every planned command or file change.
    for path in changes:
        if path in commands:
            print(f"Native registration: {shlex.join(commands[path])}")
        else:
            print(f"{'Merge' if path.exists() else 'Add'} {path}")
    if args.dry_run:
        print("Preview complete; no files written.")
        return
    if not args.yes and input("Confirm installation? [y/N] ").strip().lower() not in ("yes", "y"):
        print("Canceled; no files written.")
        return
    if not os.access("/usr/bin/ssh", os.X_OK):
        raise ValueError("Executable /usr/bin/ssh is required")
    if args.source:
        prepare_environment(runtime)
    else:
        prepare(runtime)
    # Recheck configuration after dependency installation to detect concurrent edits.
    if plan(base, local, agents, source=args.source) != (runtime, changes):
        raise ValueError("Client configuration changed; run the installer again")
    existing = [path for path in changes if path.exists()]
    if existing:
        # Source installs keep backups outside the runtime; standalone uses the runtime dir.
        backup_root = runtime
        if args.source:
            backup_root = checked_path(
                base,
                ".ssh-pool/backups" if local else ".local/share/ssh-pool-mcp-backups",
            )
            backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if local and not (backup_root / ".gitignore").exists():
                with (backup_root / ".gitignore").open("x") as ignore:
                    ignore.write("*\n")
        backup = Path(tempfile.mkdtemp(prefix="backup-", dir=backup_root))
        for path in existing:
            dest = backup / path.relative_to(base)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        print(f"Configuration backup: {backup}")
    if args.source:
        # Run native client CLI registrations one at a time, verifying each result.
        for path, command in commands.items():
            if path not in changes:
                continue
            if read(path) != originals[path]:
                raise ValueError(f"Client configuration changed; run the installer again: {path}")
            subprocess.run(command, cwd=base, check=True, timeout=60)
            if not source_registered(
                path,
                read(path),
                str(ROOT / ".venv/bin/python"),
                server_args(ROOT, base, local),
            ):
                raise ValueError(f"Could not verify ssh_pool in {path}; check the client configuration directory")
            if not local and path == base / GLOBAL_CLIENTS["codex"]:
                # New Codex user registrations from native CLI lack timeout/env vars; patch them.
                original = read(path)
                entry = tomllib.loads(original)["mcp_servers"]["ssh_pool"]
                missing = {}
                if "tool_timeout_sec" not in entry:
                    missing["tool_timeout_sec"] = 480
                if "env_vars" not in entry:
                    missing["env_vars"] = ["SSH_AUTH_SOCK"]
                if missing:
                    header = re.search(r"(?m)^[ \t]*\[mcp_servers\.ssh_pool\][ \t]*(?:#.*)?$", original)
                    if not header:
                        raise ValueError(f"Please update {path} manually with Codex timeout and environment settings")
                    from agents import toml_block
                    additions = toml_block("", missing).strip()
                    updated = original[:header.end()] + "\n" + additions + original[header.end():]
                    tomllib.loads(updated)
                    apply_changes({path: updated}, None, expected={path: original})
            print(f"Verified {path}")
            del changes[path]
        # Apply remaining file-merged configurations atomically.
        apply_changes(changes, None, expected=originals)
        print("Source registration complete without connecting. Reload the client and call list_targets to verify.")
        return
    launcher = launcher_path(base, local)
    # Apply all merges plus the executable launcher script atomically.
    apply_changes(changes, None, executable=launcher, expected=originals)
    print(f"Configure SSH targets only: {shlex.quote(str(launcher))} config")
    found = shutil.which("ssh-pool")
    if not local and (not found or Path(found).resolve() != launcher):
        print("PATH does not prioritize this command; use the absolute path above.")
    print("Installation complete without connecting. Reload the client and call list_targets to verify.")


def main() -> None:
    """Parse installer options and report installation errors."""
    parser = argparse.ArgumentParser(
        description="SSH Pool MCP quick installation", allow_abbrev=False
    )
    parser.add_argument(
        "--source", action="store_true", help="Use local source and .venv; prefer native client registration"
    )
    parser.add_argument("--scope", choices=["local", "global"], help="Current project or user")
    parser.add_argument("--project", help="Existing project root, defaults to current directory")
    parser.add_argument("--agents", help="Comma-separated client names, or all")
    parser.add_argument("--dry-run", action="store_true", help="Preview only")
    parser.add_argument("--yes", action="store_true", help="Confirm non-interactive installation")
    os.umask(0o077)
    try:
        install(parser.parse_args())
    except (KeyboardInterrupt, EOFError):
        parser.exit(130, "\nInstallation canceled.\n")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Installation failed: {exc}\n")


if __name__ == "__main__":
    main()
