"""Verify the MCP confirmation form requires explicit, informed approval."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
