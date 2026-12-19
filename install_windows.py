"""Register the Windows client with an MCP server running in WSL."""

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from agents import CLIENTS, ROOT, parse_agents, read, registration


def wsl(distro: str, *args: str, capture: bool = False, user: str | None = None) -> str:
    command = ["wsl.exe", "-d", distro]
    if user:
        command.extend(["-u", user])
    result = subprocess.run(
        [*command, "--exec", *args], check=True,
        stdout=subprocess.PIPE if capture else None, timeout=300,
    )
    return result.stdout.decode("utf-8").strip() if capture else ""


def linux_path(distro: str, path: Path, user: str | None = None) -> str:
    # Forward slashes avoid WSL's command-line parsing consuming backslashes.
    result = wsl(distro, "wslpath", "-a", path.as_posix(), capture=True, user=user)
    if not result.startswith("/") or "\n" in result:
        raise ValueError(f"WSL cannot translate path: {path}")
    return result


def build_plan(project: Path, selected: list[str], distro: str, source: str,
               workspace: str, python: str, user: str | None = None) -> dict[Path, tuple[str, str]]:
    args = ["-d", distro]
    if user:
        args.extend(["-u", user])
    args.extend(["--exec", python, source + "/server.py", "--workspace", workspace])
    changes = {}
    for filename in dict.fromkeys(CLIENTS[name] for name in selected):
        path = project / filename
        if filename == "opencode.json" and path.with_suffix(".jsonc").exists():
            if path.exists():
                raise ValueError("Both opencode.json and opencode.jsonc exist")
            path = path.with_suffix(".jsonc")
        original = read(path)
        # Antigravity clients may not show MCP elicitation forms reliably.
        client_args = [*args, "--approval", "windows"] if filename == CLIENTS["antigravity"] else args
        updated = registration(path, original, "wsl.exe", client_args)
        if original != updated:
            changes[path] = (original, updated)
    return changes


def apply_plan(changes: dict[Path, tuple[str, str]]) -> None:
    committed = []
    try:
        for path, (original, updated) in changes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if read(path) != original:
                raise ValueError(f"Configuration changed; retry: {path}")
            existed = path.exists()
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                name = temp.name
                try:
                    temp.write(updated.encode("utf-8"))
                except BaseException:
                    os.unlink(name)
                    raise
            try:
                os.replace(name, path)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
            committed.append((path, original, updated, existed))
    except BaseException:
        for path, original, updated, existed in reversed(committed):
            if read(path) != updated:
                raise RuntimeError(f"Configuration changed during rollback; inspect {path}")
            if existed:
                path.write_text(original, encoding="utf-8")
            else:
                path.unlink()
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Install project-local MCP registration using WSL")
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--agents", default="codex")
    parser.add_argument("--distro", default="Ubuntu")
    parser.add_argument("--wsl-user", help="WSL account used to install and run the MCP server")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Run this installer with Windows Python")
    try:
        project = args.project.resolve(strict=True)
        if not project.is_dir() or project in (Path.home().resolve(), Path(project.anchor)):
            raise ValueError("Choose an existing project directory, not the home or drive root")
        source = linux_path(args.distro, ROOT, args.wsl_user)
        workspace = linux_path(args.distro, project, args.wsl_user)
        home = wsl(args.distro, "printenv", "HOME", capture=True, user=args.wsl_user)
        if not home.startswith("/") or "\n" in home:
            raise ValueError("WSL user has no valid HOME")
        digest = hashlib.sha256(source.encode()).hexdigest()[:16]
        env = f"{home}/.local/share/ssh-pool-mcp/venv-{digest}"
        python = env + "/bin/python"
        changes = build_plan(project, parse_agents(args.agents), args.distro, source, workspace, python, args.wsl_user)
        print(f"WSL distro: {args.distro}\nWSL user: {args.wsl_user or '(distribution default)'}\nSource: {source}\nWorkspace: {workspace}\nVirtual environment: {env}")
        for path in changes:
            print(f"Update: {path}")
        if args.dry_run:
            print("Preview only; no changes made.")
            return
        if not args.yes and input("Install dependencies and register? [y/N] ").strip().lower() not in ("y", "yes"):
            return
        # Each argument is passed separately; no user paths are interpolated into shell code.
        wsl(args.distro, "sh", "-c", 'set -e; if [ -e "$1" ] && [ ! -f "$1/pyvenv.cfg" ]; then echo "Invalid venv: $1" >&2; exit 1; fi; if [ ! -e "$1" ]; then python3 -m venv "$1"; fi; "$1/bin/python" -m pip install -r "$2/requirements.txt"; "$1/bin/python" "$2/server.py" --help >/dev/null', "sh", env, source, user=args.wsl_user)
        apply_plan(changes)
        print("Registered. Reload the Windows client and call list_targets to verify.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Installation failed: {exc}\n")


if __name__ == "__main__":
    main()
