"""Verify the MCP confirmation form requires explicit, informed approval."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from mcp.server.elicitation import elicit_with_validation
from mcp.types import ElicitResult

from temporary import Approval, ApprovalNotGranted, ask_approval


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_sends_codex_compatible_schema(self):
        session = SimpleNamespace(
            elicit_form=AsyncMock(return_value=ElicitResult(action="accept", content={"allow": True}))
        )
        result = await elicit_with_validation(session, "Approve host?", Approval)
        schema = session.elicit_form.await_args.kwargs["requestedSchema"]
        self.assertLessEqual(set(schema), {"$schema", "type", "properties", "required"})
        self.assertEqual(schema["properties"]["allow"]["type"], "boolean")
        self.assertTrue(result.data.allow)

    def context(self, action: str, allow: bool | None = None):
        result = SimpleNamespace(
            action=action,
            data=Approval(allow=allow) if allow is not None else None,
        )
        capabilities = SimpleNamespace(elicitation=SimpleNamespace(form={}, url=None))
        return SimpleNamespace(
            session=SimpleNamespace(client_params=SimpleNamespace(capabilities=capabilities)),
            elicit=AsyncMock(return_value=result),
        )

    async def test_explicit_approval_and_instructions(self):
        ctx = self.context("accept", True)
        self.assertTrue(await ask_approval(ctx, "Approve host?"))
        self.assertIn("select the allow field", ctx.elicit.await_args.args[0])

    async def test_no_authorization_without_explicit_approval(self):
        for action, allow, reason in (
            ("accept", False, "without selecting allow"),
            ("accept", None, "without selecting allow"),
            ("decline", None, "decline"),
            ("cancel", None, "cancel"),
        ):
            with self.subTest(action=action, allow=allow):
                with self.assertRaisesRegex(ApprovalNotGranted, reason):
                    await ask_approval(self.context(action, allow), "Approve host?")

    async def test_windows_mode_requires_explicit_yes_without_elicitation(self):
        ctx = self.context("accept", True)
        with patch.dict("os.environ", {"SSH_POOL_APPROVAL": "windows"}), \
             patch("temporary.windows_approval", new=AsyncMock(return_value=False)) as dialog:
            self.assertFalse(await ask_approval(ctx, "Approve host?"))
            dialog.assert_awaited_once_with("Approve host?")
            ctx.elicit.assert_not_awaited()

    async def test_windows_dialog_accepts_only_yes(self):
        from temporary import windows_approval
        for response, expected in ((b"Yes\r\n", True), (b"No\r\n", False), (b"", False)):
            proc = SimpleNamespace(communicate=AsyncMock(return_value=(response, b"")), returncode=0)
            with self.subTest(response=response), patch("temporary.shutil.which", return_value="powershell.exe"), \
                 patch("temporary.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
                self.assertEqual(await windows_approval("Host 'example'"), expected)

    async def test_macos_dialog_accept_cancel_and_timeout(self):
        from temporary import macos_approval
        for response, expected in ((b"Allow\n", True), (b"Cancel\n", False)):
            proc = SimpleNamespace(communicate=AsyncMock(return_value=(response, b"")), returncode=0)
            with self.subTest(response=response), patch("temporary.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
                self.assertEqual(await macos_approval("Host example"), expected)
        proc = SimpleNamespace(communicate=AsyncMock(return_value=(b"Expired\n", b"")), returncode=0)
        with patch("temporary.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            with self.assertRaises(TimeoutError):
                await macos_approval("Host example")
