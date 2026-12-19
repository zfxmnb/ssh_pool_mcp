"""Direct temporary authorization is available only by explicit startup opt-in."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import server
from temporary import TemporarySessions


class DirectAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name)
        self.enterContext(patch.object(server, "project", self.project, create=True))
        self.enterContext(patch.object(server, "project_only", False))
        self.enterContext(patch.object(server, "direct_authorization_enabled", False))
        self.enterContext(patch.object(server, "temporary", TemporarySessions()))
        self.configured = self.enterContext(patch.object(server, "project_configured", new=AsyncMock(return_value=False)))
        self.start = self.enterContext(patch.object(server.temporary, "start", new=AsyncMock()))
        self.ctx = SimpleNamespace(
            session=SimpleNamespace(client_params=SimpleNamespace(clientInfo=SimpleNamespace(name="test-agent"))),
            request_context=SimpleNamespace(meta=SimpleNamespace(threadId="test-thread")),
        )

    async def test_disabled_by_default(self):
        with self.assertRaisesRegex(ValueError, "disabled"):
            await server.authorize_ssh_direct(self.ctx, "192.0.2.1")
        self.start.assert_not_awaited()

    async def test_enabled_scopes_target_and_does_not_connect(self):
        server.direct_authorization_enabled = True
        result = await server.authorize_ssh_direct(self.ctx, "192.0.2.1", "deploy", 2222, "/srv")
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["confirmation"], "none")
        self.assertEqual(result["expires_in_s"], server.TEMPORARY_SECONDS)
        grant, thread, _connect = self.start.await_args.args
        self.assertEqual((grant.project, grant.client_id, thread), (str(self.project), "test-agent", "test-thread"))
        self.assertEqual((grant.target.ip, grant.target.user, grant.target.port, grant.target.cwd),
                         ("192.0.2.1", "deploy", 2222, "/srv"))
        self.assertEqual(result["session_id"], grant.session_id)
        self.assertFalse((self.project / ".ssh-pool").exists())

    async def test_configured_strict_and_pending_rejected(self):
        server.direct_authorization_enabled = True
        for mode in ("configured", "strict", "pending"):
            with self.subTest(mode=mode):
                self.configured.return_value = mode == "configured"
                server.project_only = mode == "strict"
                server.temporary.prompting = mode == "pending"
                with self.assertRaises(ValueError):
                    await server.authorize_ssh_direct(self.ctx, "192.0.2.1")
                self.start.assert_not_awaited()
