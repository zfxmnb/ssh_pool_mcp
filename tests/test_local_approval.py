"""Desktop approval stays separate from authorization and is consumed once."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import server
from temporary import ApprovalNotGranted, TemporarySessions


class LocalApprovalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.project = self.enterContext(patch.object(server, "project", Path(self.directory.name), create=True))
        self.enterContext(patch.object(server, "temporary", TemporarySessions()))
        self.enterContext(patch.object(server, "local_approvals", {}))
        self.enterContext(patch.object(server, "project_only", False))
        self.enterContext(patch.object(server, "project_configured", new=AsyncMock(return_value=False)))
        self.session = SimpleNamespace(client_params=SimpleNamespace(clientInfo=SimpleNamespace(name="test-agent")))
        self.ctx = self.context(self.session, "thread-a")
        self.start = self.enterContext(patch.object(server.temporary, "start", new=AsyncMock()))

    @staticmethod
    def context(session, thread):
        return SimpleNamespace(session=session, request_context=SimpleNamespace(meta=SimpleNamespace(threadId=thread)))

    async def request(self):
        return await server.request_local_approval(self.ctx, "192.0.2.1", "deploy", 2222, "/srv")

    async def test_cancel_never_opens_desktop_or_grants(self):
        with patch.object(server, "confirm", new=AsyncMock(side_effect=ApprovalNotGranted("cancel"))), \
             patch.object(server, "desktop_approval", new=AsyncMock()) as desktop:
            result = await server.prepare_ssh(self.ctx, "192.0.2.1")
            self.assertEqual(result["status"], "cancelled")
            desktop.assert_not_awaited()
            self.start.assert_not_awaited()

    async def test_rejection_and_unavailable_never_grant(self):
        for outcome, expected in ((False, "denied"), (RuntimeError("unavailable"), "unavailable")):
            with self.subTest(expected=expected), patch.object(server, "desktop_approval", new=AsyncMock(side_effect=outcome if isinstance(outcome, Exception) else None, return_value=outcome)):
                result = await self.request()
                await server.local_approvals[result["request_id"]].task
                checked = await server.check_local_approval(self.ctx, result["request_id"])
                self.assertEqual(checked["status"], expected)
                self.start.assert_not_awaited()

    async def test_timeout_never_grants(self):
        async def never(_message):
            await asyncio.Event().wait()
        with patch.object(server, "LOCAL_APPROVAL_SECONDS", 0.02), patch.object(server, "desktop_approval", new=never):
            result = await self.request()
            await server.local_approvals[result["request_id"]].task
            checked = await server.check_local_approval(self.ctx, result["request_id"])
            self.assertEqual(checked["status"], "expired")
            self.start.assert_not_awaited()

    async def test_cancelled_desktop_task_never_grants(self):
        async def never(_message):
            await asyncio.Event().wait()
        with patch.object(server, "desktop_approval", new=never):
            result = await self.request()
            pending = server.local_approvals[result["request_id"]]
            await asyncio.sleep(0)
            pending.task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending.task
            checked = await server.check_local_approval(self.ctx, result["request_id"])
            self.assertEqual(checked["status"], "cancelled")
            self.start.assert_not_awaited()

    async def test_expired_approval_cannot_be_consumed(self):
        with patch.object(server, "desktop_approval", new=AsyncMock(return_value=True)):
            result = await self.request()
            pending = server.local_approvals[result["request_id"]]
            await pending.task
            pending.expires = 0
            checked = await server.check_local_approval(self.ctx, result["request_id"])
            self.assertEqual(checked["status"], "expired")
            self.start.assert_not_awaited()

    async def test_approval_bound_to_connection_and_thread_and_consumed(self):
        with patch.object(server, "desktop_approval", new=AsyncMock(return_value=True)):
            result = await self.request()
            request_id = result["request_id"]
            await server.local_approvals[request_id].task
            with self.assertRaises(ValueError):
                await server.check_local_approval(self.context(self.session, "thread-b"), request_id)
            other = SimpleNamespace(client_params=self.session.client_params)
            with self.assertRaises(ValueError):
                await server.check_local_approval(self.context(other, "thread-a"), request_id)
            checked = await server.check_local_approval(self.ctx, request_id)
            self.assertEqual(checked["status"], "ready")
            self.assertEqual(checked["target"]["ip"], "192.0.2.1")
            self.start.assert_awaited_once()
            self.assertEqual((await server.check_local_approval(self.ctx, request_id))["status"], "consumed")

    async def test_inventory_change_cancels_approved_request(self):
        with patch.object(server, "desktop_approval", new=AsyncMock(return_value=True)):
            result = await self.request()
            await server.local_approvals[result["request_id"]].task
            server.project_configured.return_value = True
            checked = await server.check_local_approval(self.ctx, result["request_id"])
            self.assertEqual(checked["status"], "cancelled")
            self.start.assert_not_awaited()

    async def test_concurrent_checks_create_only_one_grant(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def start(*_args):
            started.set()
            await release.wait()

        self.start.side_effect = start
        with patch.object(server, "desktop_approval", new=AsyncMock(return_value=True)):
            result = await self.request()
            request_id = result["request_id"]
            await server.local_approvals[request_id].task
            first = asyncio.create_task(server.check_local_approval(self.ctx, request_id))
            await started.wait()
            second = await server.check_local_approval(self.ctx, request_id)
            self.assertEqual(second["status"], "consumed")
            release.set()
            self.assertEqual((await first)["status"], "ready")
            self.start.assert_awaited_once()

    async def test_project_change_cancels_approved_request(self):
        with patch.object(server, "desktop_approval", new=AsyncMock(return_value=True)):
            result = await self.request()
            await server.local_approvals[result["request_id"]].task
            (self.project / "new-file").write_text("changed")
            checked = await server.check_local_approval(self.ctx, result["request_id"])
            self.assertEqual(checked["status"], "cancelled")
            self.start.assert_not_awaited()
