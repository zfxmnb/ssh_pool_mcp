"""Tests for confirmation-gated project and shared target persistence."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import server
from common import SHARED_TARGETS, TARGETS, Inventory, Request, Target
from init_project import save_inventory


class SavedTargetTests(unittest.IsolatedAsyncioTestCase):
    """Verify save_target behavior and scope-specific revalidation."""

    def setUp(self) -> None:
        """Set up an isolated project, home directory and target fixture."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / "workspace"
        self.project.mkdir()
        self.shared = self.home / SHARED_TARGETS
        self.inventory = self.project / TARGETS
        self.target = Target(ip="192.0.2.10", user="root", cwd="~/")
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.enterContext(patch.object(server, "project", self.project, create=True))

    async def test_explicit_project_save_writes_without_confirmation(self) -> None:
        """Explicit project saves write only the inventory immediately, not client configs."""
        ctx = Mock()
        result = await server.save_target(ctx, ip=self.target.ip)
        self.assertEqual(result["scope"], "project")
        self.assertEqual(result["status"], "saved")
        self.assertEqual(Inventory.load(self.project).targets, [self.target])
        self.assertEqual(list(self.project.iterdir()), [self.inventory.parent])
        self.assertFalse(self.shared.exists())

    async def test_invalid_arguments_cannot_write(self) -> None:
        """Invalid arguments never write inventory files."""
        ctx = Mock()
        with self.assertRaises(ValueError):
            await server.save_target(ctx, ip=self.target.ip, port=0)
        self.assertFalse(self.shared.exists())
        self.assertFalse(self.inventory.exists())

    async def test_broker_revalidates_only_requested_scope(self) -> None:
        """verify_target checks only the scope named in the request."""
        req = Request(
            project=str(self.project),
            target_scope="global",
            session_id="one",
            target=self.target,
            command="pwd",
            cwd=None,
            timeout_s=5,
        )
        save_inventory(self.project, self.target)
        with self.assertRaises(ValueError):
            await req.verify_target()
        save_inventory(self.project, self.target, scope="global")
        await req.verify_target()
        self.shared.unlink()
        with self.assertRaises(ValueError):
            await req.verify_target()
        # Switching the request to project scope succeeds against the project inventory.
        await req.model_copy(update={"target_scope": "project"}).verify_target()

    def test_global_rejects_symlink_and_never_touches_project(self) -> None:
        """Shared inventory symlinks are rejected without modifying project files."""
        self.shared.parent.mkdir()
        self.shared.symlink_to(self.home / "unrelated")
        with self.assertRaises(ValueError):
            save_inventory(self.project, self.target, scope="global")
        self.assertFalse((self.home / "unrelated").exists())
        self.assertFalse(self.inventory.exists())
