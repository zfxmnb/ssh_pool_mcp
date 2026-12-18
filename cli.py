"""Manage SSH targets for the current project."""

import argparse
from pathlib import Path

from common import ROOT, TARGETS, Target
from init_project import project_dir, prompt, prompt_target, setup


def configure(args: argparse.Namespace) -> None:
    """Add a project target using arguments or interactive prompts.

    Args:
        args: Parsed command-line arguments (project, ip, user, port, cwd).

    Raises:
        ValueError: If the project path is invalid or restricted for a local
            installation.
    """
    # A locally installed launcher is restricted to its own project.
    local = ROOT.name == "runtime" and ROOT.parent.name == ".ssh-pool"
    # Local launcher lives under <project>/.ssh-pool/runtime; global uses cwd.
    project = ROOT.parent.parent if local else Path.cwd()
    if args.project is not None:
        requested = project_dir(args.project)
        # Prevent a project-local launcher from writing into another project.
        if local and requested != project:
            raise ValueError(f"The local command only manages its installation project: {project}")
        project = requested
    if args.ip is None:
        # Interactive mode prompts for each field and confirms before writing.
        print(f"Target inventory: {project / TARGETS}")
        ip = prompt("Target IP", Target.normalize, "Enter a valid IPv4 or IPv6 address")
        target = prompt_target(args, ip)
        print(f"Target: {target.ip}  User: {target.user}  Port: {target.port}  Directory: {target.cwd}")
        if input("Write target inventory? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Canceled; no files written.")
            return
    else:
        # Supplying --ip writes directly with documented defaults.
        target = Target(
            ip=args.ip,
            user=args.user if args.user is not None else "root",
            port=args.port if args.port is not None else 22,
            cwd=args.cwd if args.cwd is not None else "~/",
        )
    setup(project, target, agents=None)
    print(f"Inventory: {project / TARGETS}. Reload MCP after first creation.")


def main() -> None:
    """Parse the command-line arguments and dispatch the project tool."""
    parser = argparse.ArgumentParser(prog="ssh-pool", description="SSH Pool MCP project tool")
    commands = parser.add_subparsers(required=True)
    config = commands.add_parser(
        "config", help="Add an SSH target", description="Prompt for confirmation without --ip; write directly when --ip is supplied."
    )
    config.add_argument("--project", help="Global command defaults to current directory; local command is limited to its project")
    config.add_argument("--ip", help="IPv4 or IPv6 address")
    config.add_argument("--user", help="SSH user, default root")
    config.add_argument("--port", type=int, help="SSH port, default 22")
    config.add_argument("--cwd", help="Remote directory, default ~/")
    args = parser.parse_args()
    try:
        configure(args)
    except (KeyboardInterrupt, EOFError):
        # Treat Ctrl+C/EOF as user cancellation.
        parser.exit(130, "\nConfiguration canceled.\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Configuration failed: {exc}\n")


if __name__ == "__main__":
    main()
