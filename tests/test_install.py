"""Installer planning tests for scopes, merges, conflicts and path safety."""

import json
import os
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from agents import CLIENTS, ROOT
from install import GLOBAL_CLIENTS, launcher_path, plan, prepare
from init_project import apply_changes


class InstallTests(unittest.TestCase):
    """Verify standalone installation planning and rollback behavior."""

    def setUp(self) -> None:
        """Create isolated home and project directories with a patched HOME."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "project with spaces"
        self.home.mkdir()
        self.project.mkdir()
        env = patch.dict(os.environ, HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)

    def test_scopes_and_idempotent_registration(self) -> None:
        """Both scopes write expected configs and planning is idempotent."""
        for local, base, clients in (
            (True, self.project, CLIENTS),
            (False, self.home, GLOBAL_CLIENTS),
        ):
            runtime, changes = plan(base, local, list(clients))
            configs = {base / item for item in clients.values()}
            launcher = launcher_path(base, local)
            self.assertEqual(
                set(changes),
                configs | {launcher, runtime / "cli.py", runtime / "init_project.py"},
            )
            runtime.mkdir(parents=True)
            (runtime / ".installed").write_text("ssh_pool_v1\n")
            apply_changes(changes, None, executable=launcher)
            self.assertTrue(os.access(launcher, os.X_OK))
            # Every client entry must launch the runtime python and server.py.
            for path in configs:
                if path.suffix == ".toml":
                    server = tomllib.loads(path.read_text())["mcp_servers"]["ssh_pool"]
                else:
                    config = json.loads(path.read_text())
                    server = config.get("mcp", config.get("mcpServers"))["ssh_pool"]
                cmd = server["command"]
                argv = cmd if isinstance(cmd, list) else [cmd, *server["args"]]
                expected = [
                    str(runtime / ".venv/bin/python"),
                    str(runtime / "server.py"),
                ]
                self.assertEqual(
                    argv, expected + (["--workspace", str(base)] if local else [])
                )
            # Re-planning after writing produces no changes.
            self.assertFalse(plan(base, local, list(clients))[1])
            self.assertFalse((base / ".ssh-pool/targets.toml").exists())
            if local:
                self.assertFalse(list(self.home.iterdir()))

    def test_merge_and_conflict_preflight(self) -> None:
        """Existing JSON servers are preserved and conflicts fail before writes."""
        config = self.home / ".claude.json"
        config.write_text('{"other":true,"mcpServers":{"existing":{}}}')
        _, changes = plan(self.home, False, ["claude"])
        merged = json.loads(changes[config])
        self.assertTrue(merged["other"])
        self.assertIn("existing", merged["mcpServers"])
        config.write_text('{"mcpServers":{"ssh_pool":{}}}')
        with self.assertRaisesRegex(ValueError, "ssh_pool"):
            plan(self.home, False, ["codex", "claude"])
        self.assertEqual(list(self.home.iterdir()), [config])

    def test_reject_unsafe_paths(self) -> None:
        """Home/root local installs and symlinked configuration paths are rejected."""
        with self.assertRaises(ValueError):
            plan(self.home, True, ["codex"])
        (self.project / ".ssh-pool").symlink_to(self.home)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            plan(self.project, True, ["cursor"])
        (self.home / ".config").symlink_to(self.project)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            plan(self.home, False, ["opencode"])

    def test_failed_venv_cleanup_and_unmanaged_directory(self) -> None:
        """A failed runtime preparation cleans up; unknown directories are protected."""
        runtime, _ = plan(self.project, True, ["codex"])
        with patch("install.subprocess.run", side_effect=OSError("venv failed")):
            with self.assertRaisesRegex(OSError, "venv failed"):
                prepare(runtime)
        self.assertFalse(runtime.exists())
        runtime.mkdir()
        with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
            plan(self.project, True, ["codex"])

    def test_shell_preview_and_invalid_flags_leave_no_files(self) -> None:
        """The shell wrapper previews valid invocations and rejects invalid flags."""
        for flags, ok in [
            (["--scope", "local", "--agents", "all", "--dry-run"], True),
            (["--scope", "global", "--agents", "codex", "--dry-run"], True),
            (
                ["--scope", "global", "--project", ".", "--agents", "codex", "--yes"],
                False,
            ),
            (["--yes"], False),
        ]:
            result = subprocess.run(
                ["bash", str(ROOT / "install.sh"), *flags],
                cwd=self.project,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertFalse(list(self.project.iterdir()))
        self.assertFalse((self.home / ".codex").exists())
