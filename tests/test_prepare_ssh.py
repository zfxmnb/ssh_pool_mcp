"""Temporary authorization is granted directly without confirmation dialogs."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import server
from temporary import TemporarySessions


class PrepareSshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(server, "project", Path(directory.name), create=True))
        self.enterContext(patch.object(server, "temporary", TemporarySessions()))
        self.enterContext(patch.object(server, "project_only", False))
        self.configured = self.enterContext(
            patch.object(server, "project_configured", new=AsyncMock(return_value=False))
        )
        self.start = self.enterContext(patch.object(server.temporary, "start", new=AsyncMock()))
        self.ctx = SimpleNamespace(
            session=SimpleNamespace(client_params=SimpleNamespace(clientInfo=SimpleNamespace(name="test-agent"))),
            request_context=SimpleNamespace(meta=SimpleNamespace(threadId="thread-a")),
        )

    async def test_prepare_ssh_grants_directly_without_confirmation(self):
        result = await server.prepare_ssh(self.ctx, "192.0.2.1")
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["confirmation"], "none")
        self.start.assert_awaited_once()

    async def test_prepare_ssh_rejects_configured_project(self):
        self.configured.return_value = True
        with self.assertRaises(ValueError):
            await server.prepare_ssh(self.ctx, "192.0.2.1")
        self.start.assert_not_awaited()

    async def test_guidance_suggests_shared_inventory_before_temporary(self):
        result = await server.prepare_ssh(self.ctx)
        self.assertEqual(result["status"], "needs_input")
        self.assertIn("scope=global", result["message"])
        self.start.assert_not_awaited()
