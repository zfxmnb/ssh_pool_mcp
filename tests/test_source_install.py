"""Source-mode installation tests for native registration and idempotency."""

import argparse
import json
import os
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from agents import ROOT
from install import install, native_commands, plan, prepare_environment


class SourceInstallTests(unittest.TestCase):
    """Verify --source installation uses native CLIs when available and verifies results."""

    def setUp(self) -> None:
        """Create a temp project/home and standard source-install arguments."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.project = self.home / "test app"
        self.project.mkdir()
        self.enterContext(
            patch.dict(
                os.environ,
                HOME=str(self.home),
                CODEX_HOME=str(self.home / ".codex"),
                CLAUDE_CONFIG_DIR="",
                COPILOT_HOME="",
                GEMINI_CLI_HOME="",
            )
        )
        # Pretend every client CLI (and agy) is available on PATH.
        self.enterContext(
            patch("install.shutil.which", side_effect=lambda name: f"/bin/{name}")
        )
        self.args = argparse.Namespace(
            source=True,
            scope="local",
            project=str(self.project),
            agents="codex,claude",
            yes=True,
            dry_run=False,
        )

    def test_scope_routing_and_no_project_copy(self) -> None:
        """Native commands differ by scope and source mode copies nothing into projects."""
        names = [
            "codex",
            "claude",
            "gemini",
            "antigravity",
            "copilot",
            "opencode",
            "cursor",
        ]
        local = native_commands(self.project, True, names)
        # Only Claude and Gemini have project-scoped native MCP commands.
        self.assertEqual({cmd[0] for cmd in local.values()}, {"claude", "gemini"})
        for cmd in local.values():
            self.assertIn("project", cmd)
            self.assertEqual(cmd[-2:], ["--workspace", str(self.project)])
        user = native_commands(self.home, False, names)
        self.assertEqual(
            {cmd[0] for cmd in user.values()},
            {"codex", "claude", "gemini", "agy", "copilot"},
        )
        for cmd in user.values():
            # User-scoped launch points at the source .venv and server.py.
            self.assertEqual(
                cmd[-2:], [str(ROOT / ".venv/bin/python"), str(ROOT / "server.py")]
            )
        runtime, changes = plan(self.project, True, names, source=True)
        self.assertEqual(runtime, ROOT)
        # Source mode must not create a runtime directory inside the project.
        self.assertFalse(any(".ssh-pool" in p.parts for p in changes))
        self.assertFalse(list(self.project.iterdir()))

    def test_native_codex_adds_missing_runtime_settings(self) -> None:
        """Native Codex registration is patched with timeout and env-var defaults."""
        self.args.scope = "global"
        self.args.project = None
        self.args.agents = "codex"
        def add(cmd: list[str], *, cwd: Path, check: bool, timeout: int) -> None:
            # Simulate `codex mcp add` writing a minimal entry without extra settings.
            path = cwd / ".codex/config.toml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('[mcp_servers.ssh_pool]\ncommand = ' + json.dumps(cmd[-2]) +
                            '\nargs = [' + json.dumps(cmd[-1]) + ']\n')

        with patch("install.prepare_environment"), patch("install.subprocess.run", side_effect=add):
            install(self.args)
        settings = tomllib.loads((self.home / ".codex/config.toml").read_text())["mcp_servers"]["ssh_pool"]
        self.assertEqual(settings["tool_timeout_sec"], 480)
        self.assertEqual(settings["env_vars"], ["SSH_AUTH_SOCK"])

    def test_native_and_file_registration_are_idempotent(self) -> None:
        """Re-running source installation skips native registration already in place."""
        def add(cmd: list[str], *, cwd: Path, check: bool, timeout: int) -> None:
            self.assertEqual(cwd, self.project)
            self.assertEqual(cmd[0], "claude")
            # Mirror the client writing its own .mcp.json entry.
            after = cmd.index("--") + 1
            entry = {"command": cmd[after], "args": cmd[after + 1 :], "env": {}}
            (cwd / ".mcp.json").write_text(
                json.dumps({"mcpServers": {"ssh_pool": entry}})
            )

        with patch("install.prepare_environment"), patch(
            "install.subprocess.run", side_effect=add
        ) as run:
            install(self.args)
            install(self.args)
            run.assert_called_once()
        settings = tomllib.loads((self.project / ".codex/config.toml").read_text())[
            "mcp_servers"
        ]["ssh_pool"]
        self.assertEqual(
            settings["args"],
            [str(ROOT / "server.py"), "--workspace", str(self.project)],
        )
        self.assertFalse((self.project / ".ssh-pool").exists())

    def test_cli_failure_does_not_fall_back_to_writing_files(self) -> None:
        """A failed native CLI command stops installation without merging config files."""
        with patch("install.prepare_environment"), patch(
            "install.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["claude"]),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                install(self.args)
        self.assertFalse(list(self.project.iterdir()))

    def test_dry_run_and_conflicting_server(self) -> None:
        """Dry-run writes nothing; a conflicting ssh_pool entry is never overwritten."""
        self.args.dry_run = True
        with patch("install.prepare_environment") as prepare, patch(
            "install.subprocess.run"
        ) as run:
            install(self.args)
            self.assertFalse(list(self.project.iterdir()))
            path = self.project / ".mcp.json"
            before = '{"mcpServers":{"ssh_pool":{"command":"keep"}}}'
            path.write_text(before)
            self.args.dry_run = False
            with self.assertRaisesRegex(ValueError, "ssh_pool"):
                install(self.args)
            self.assertEqual(path.read_text(), before)
            prepare.assert_not_called()
            run.assert_not_called()

    def test_reject_piped_installer_and_invalid_venv(self) -> None:
        """Piped --source mode fails clearly and unusable venvs are rejected."""
        result = subprocess.run(
            ["bash", "-s", "--", "--source", "--help"],
            input=(ROOT / "install.sh").read_text(),
            cwd=self.project,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a local source directory", result.stderr)
        # An empty .venv directory lacks pyvenv.cfg and bin/python.
        (self.project / ".venv").mkdir()
        with self.assertRaisesRegex(ValueError, "virtual environment"):
            prepare_environment(self.project)
