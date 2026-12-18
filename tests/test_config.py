"""CLI configuration tests for interactive input, flags and launcher binding."""

import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import LEGACY_TARGETS, ROOT, TARGETS, Inventory, Target
from init_project import apply_changes
from install import launcher_path, plan


class ConfigTests(unittest.TestCase):
    """Exercise cli.py config through subprocesses and installation planning."""

    def setUp(self) -> None:
        """Create a temporary project path containing spaces and quotes."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project 'demo'"
        self.project.mkdir()
        self.inventory = self.project / TARGETS

    def config(self, *args: str, answers: str = "", ok: bool = True) -> None:
        """Run cli.py config with optional stdin answers and check exit status."""
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "cli.py"), "config", *args],
            cwd=self.project,
            input=answers,
            capture_output=True,
            text=True,
            timeout=12,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_interactive_cancel_and_retry_invalid_input(self) -> None:
        """Interactive mode cancels on blank confirmation and retries invalid input."""
        self.config(answers="192.0.2.1\n\n\n\n\n")
        self.config(answers="192.0.2.1\n", ok=False)
        self.assertFalse(list(self.project.iterdir()))
        # Sequence: bad IP, valid IP, default user/port/cwd, then confirm y.
        self.config(answers="bad\n192.0.2.1\n\n0\n\nrelative\n\ny\n")
        self.assertEqual(
            Inventory.load(self.project).targets,
            [Target(ip="192.0.2.1", user="root", port=22, cwd="~/")],
        )
        self.assertEqual(self.inventory.stat().st_mode & 0o777, 0o600)

    def test_flags_preserve_other_files_and_reject_conflicts(self) -> None:
        """Non-interactive flags preserve unrelated files and reject cwd conflicts."""
        guide = self.project / "AGENTS.md"
        guide.write_text("keep me")
        config = self.project / ".mcp.json"
        config.write_text("not JSON")
        self.config("--ip", "192.0.2.1")
        first = self.inventory.stat().st_ino
        # An IPv4-mapped equivalent must be recognized as the same target (no rewrite).
        self.config("--ip", "::ffff:192.0.2.1")
        self.assertEqual(first, self.inventory.stat().st_ino)
        self.config("--ip", "192.0.2.1", "--cwd", "/other", ok=False)
        self.config(
            "--ip",
            "192.0.2.1",
            "--user",
            "dev",
            "--port",
            "2222",
            "--cwd",
            "/srv/my app",
        )
        targets = Inventory.load(self.project).targets
        self.assertEqual(len(targets), 2)
        self.assertEqual(
            targets[1], Target(ip="192.0.2.1", user="dev", port=2222, cwd="/srv/my app")
        )
        self.assertEqual(guide.read_text(), "keep me")
        self.assertEqual(config.read_text(), "not JSON")
        self.assertEqual(list(self.inventory.parent.iterdir()), [self.inventory])

    def test_invalid_parameters_legacy_and_symlinks_fail_closed(self) -> None:
        """Invalid parameters, conflicting legacy files and symlinks write nothing."""
        for args in (
            ("--ip", "bad"),
            ("--ip", "192.0.2.1", "--port", "0"),
            ("--ip", "192.0.2.1", "--user", "-p"),
        ):
            self.config(*args, ok=False)
        self.assertFalse(list(self.project.iterdir()))
        # A legacy inventory with invalid content prevents migration/writes.
        legacy = self.project / LEGACY_TARGETS
        legacy.parent.mkdir()
        legacy.write_text("preserve")
        self.config("--ip", "192.0.2.1", ok=False)
        self.assertFalse(self.inventory.exists())
        self.assertEqual(legacy.read_text(), "preserve")
        other = legacy.rename(self.root / "other")
        self.inventory.parent.mkdir()
        self.inventory.symlink_to(other)
        self.config("--ip", "192.0.2.1", ok=False)
        self.assertEqual(other.read_text(), "preserve")

    def test_concurrent_append(self) -> None:
        """Concurrent CLI runs serialize through the project lock without loss."""
        ips = [f"192.0.2.{i}" for i in range(1, 7)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(self.config, "--ip", ip) for ip in ips + ips[:1]]
            for job in jobs:
                job.result()
        self.assertCountEqual([t.ip for t in Inventory.load(self.project).targets], ips)

    def test_installed_launchers_bind_to_correct_project(self) -> None:
        """Local launchers stay bound to their project; global launchers follow cwd."""
        home = self.root / "home"
        home.mkdir()
        for local, base in ((True, self.project), (False, home)):
            launcher = launcher_path(base, local)
            runtime, changes = plan(base, local, ["codex"])
            python = runtime / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            # Preserve the interpreter's virtual environment when the launcher
            # executes it; a symlink to the binary alone loses pyvenv.cfg.
            python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
            python.chmod(0o700)
            for name in ("agents.py", "common.py"):
                shutil.copyfile(ROOT / name, runtime / name)
            apply_changes(changes, None, executable=launcher)
            command = [str(launcher), "config", "--ip", "192.0.2.3"]
            result = subprocess.run(
                command, cwd=self.root, capture_output=True, timeout=12
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            # Global launcher writes to its cwd; local launcher writes to its project.
            self.assertEqual((self.root / TARGETS).exists(), not local)
            self.assertTrue(self.inventory.exists())
            other = subprocess.run(
                [*command, "--project", str(home)],
                cwd=self.root,
                capture_output=True,
                timeout=12,
            )
            # Only the global launcher may target another project directory.
            self.assertEqual(other.returncode == 0, not local)
            self.assertEqual((home / TARGETS).exists(), not local)
            self.assertFalse((self.project / "AGENTS.md").exists())

    def test_do_not_replace_an_existing_command(self) -> None:
        """Existing non-ssh-pool launchers are never overwritten."""
        for local in (True, False):
            launcher = launcher_path(self.project, local)
            launcher.parent.mkdir(parents=True)
            launcher.write_text("user script")
            with self.assertRaisesRegex(ValueError, "command already exists"):
                plan(self.project, local, ["codex"])
            self.assertEqual(launcher.read_text(), "user script")
