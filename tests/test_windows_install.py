"""Windows-to-WSL registration planning tests."""

import tempfile
import json
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from install_windows import apply_plan, build_plan, wsl


class WindowsInstallTests(unittest.TestCase):
    def test_antigravity_uses_windows_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            changes = build_plan(project, ["antigravity"], "Ubuntu", "/src", "/project", "/env/python")
            apply_plan(changes)
            config = json.loads((project / ".agents/mcp_config.json").read_text(encoding="utf-8"))
            self.assertEqual(config["mcpServers"]["ssh_pool"]["args"][-2:], ["--approval", "windows"])

    def test_explicit_wsl_user_is_used_for_install_and_registration(self) -> None:
        with patch("install_windows.subprocess.run") as run:
            wsl("Ubuntu", "printenv", "HOME", user="administrator")
            self.assertEqual(run.call_args.args[0], ["wsl.exe", "-d", "Ubuntu", "-u", "administrator", "--exec", "printenv", "HOME"])
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            changes = build_plan(project, ["codex"], "Ubuntu", "/src", "/project", "/home/administrator/env/bin/python", "administrator")
            apply_plan(changes)
            config = tomllib.loads((project / ".codex/config.toml").read_text())
            self.assertEqual(config["mcp_servers"]["ssh_pool"]["args"][:5], ["-d", "Ubuntu", "-u", "administrator", "--exec"])
    def test_register_and_repeat_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project name"
            project.mkdir()
            arguments = (project, ["codex"], "Ubuntu", "/mnt/d/source name",
                         "/mnt/d/project name", "/home/user/env/bin/python")
            changes = build_plan(*arguments)
            apply_plan(changes)
            config = tomllib.loads((project / ".codex/config.toml").read_text())
            entry = config["mcp_servers"]["ssh_pool"]
            self.assertEqual(entry["command"], "wsl.exe")
            self.assertEqual(entry["args"], ["-d", "Ubuntu", "--exec", "/home/user/env/bin/python",
                                              "/mnt/d/source name/server.py", "--workspace", "/mnt/d/project name"])
            self.assertEqual(build_plan(*arguments), {})

    def test_rejects_conflicting_registration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            path = project / ".codex/config.toml"
            path.parent.mkdir()
            path.write_text('[mcp_servers.ssh_pool]\ncommand = "other"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "different ssh_pool"):
                build_plan(project, ["codex"], "Ubuntu", "/src", "/project", "/env/python")

    def test_rejects_concurrent_edits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            changes = build_plan(project, ["codex"], "Ubuntu", "/src", "/project", "/env/python")
            path = project / ".codex/config.toml"
            path.parent.mkdir()
            path.write_text("# changed\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "changed"):
                apply_plan(changes)
            self.assertEqual(path.read_text(), "# changed\n")
