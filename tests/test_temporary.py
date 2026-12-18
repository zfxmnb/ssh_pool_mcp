"""Tests for temporary grant expiry, scope checks and disconnect revocation."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from broker import Broker
from common import TARGETS, Request, Target, TemporaryGrant


class TemporaryTests(unittest.IsolatedAsyncioTestCase):
    """Verify temporary grants fail closed on expiry, scope mismatch and disconnect."""

    def setUp(self) -> None:
        """Create an isolated broker, grant, request and mock client pipe."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve()
        self.broker = Broker()
        self.grant = TemporaryGrant(
            project=str(self.project),
            client_id="test",
            session_id="temporary",
            target=Target(ip="192.0.2.10", user="agent"),
            token="f" * 64,
        )
        self.req = Request(
            **self.grant.model_dump(), command="pwd", cwd=None, timeout_s=1
        )
        self.reader = asyncio.StreamReader()
        self.writer = Mock(spec=asyncio.StreamWriter)

    async def test_expiry_and_wrong_scope_fail_closed(self) -> None:
        """An expired grant and any mismatched scope/client/session are rejected."""
        # Shorten grant lifetime so the hold_grant task expires within the test.
        with patch("broker.TEMPORARY_SECONDS", 0.15):
            task = asyncio.create_task(
                self.broker.hold_grant(self.grant, self.reader, self.writer)
            )
            async with asyncio.timeout(2):
                while not self.writer.write.called:
                    await asyncio.sleep(0.005)
                await self.broker.verify(self.req)
                for change in (
                    {"client_id": "other"},
                    {"session_id": "other"},
                    {"token": "0" * 64},
                ):
                    with self.assertRaisesRegex(ValueError, "authorization"):
                        await self.broker.verify(self.req.model_copy(update=change))
                await task
        with self.assertRaisesRegex(ValueError, "authorization"):
            await self.broker.verify(self.req)

    async def test_target_list_appearing_mid_session_blocks_temporary_access(
        self,
    ) -> None:
        """Creating an inventory revokes existing temporary authorization."""
        self.broker.grants[self.grant.token] = self.grant
        path = self.project / TARGETS
        path.parent.mkdir()
        path.write_text("invalid configuration")
        with self.assertRaisesRegex(ValueError, "authorization"):
            await self.broker.verify(self.req)
        with self.assertRaisesRegex(ValueError, "inventory"):
            await self.broker.hold_grant(self.grant, self.reader, self.writer)

    async def test_mcp_disconnect_revokes_grant(self) -> None:
        """EOF on the client pipe immediately removes the grant."""
        self.reader.feed_eof()
        await self.broker.hold_grant(self.grant, self.reader, self.writer)
        self.assertFalse(self.broker.grants)
        with self.assertRaisesRegex(ValueError, "authorization"):
            await self.broker.verify(self.req)
