"""Regression tests for authorization revocation, locking and migration edge cases."""

import asyncio
import fcntl
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import server
from broker import Broker
from common import LEGACY_TARGETS, TARGETS, Request, Target, TemporaryGrant
from init_project import apply_changes, save_inventory


class ReviewFixTests(unittest.IsolatedAsyncioTestCase):
    """Cover specific edge cases that previously allowed unsafe behavior."""

    async def test_temporary_grant_stays_revoked_after_inventory_removed(self):
        """Once an inventory appears, temporary grants stay revoked even if removed."""
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            broker = Broker()
            grant = TemporaryGrant(project=str(project), client_id='client', session_id='one',
                                   target=Target(ip='192.0.2.1', user='root'), token='a' * 64)
            reader = asyncio.StreamReader()
            writer = Mock(spec=asyncio.StreamWriter)
            task = asyncio.create_task(broker.hold_grant(grant, reader, writer))
            try:
                async with asyncio.timeout(2):
                    while not writer.write.called:
                        await asyncio.sleep(0.01)
                req = Request(**grant.model_dump(), command='true', cwd=None, timeout_s=1)
                await broker.verify(req)
                target = project / TARGETS
                target.parent.mkdir()
                target.write_text('temporary')
                target.unlink()
                with self.assertRaisesRegex(ValueError, 'authorization'):
                    await broker.verify(req)
            finally:
                # Closing the pipe triggers grant cleanup and releases the task.
                reader.feed_eof()
                await task

    async def test_cancellation_while_waiting_for_lock(self):
        """Cancelling save_target while it waits for the project lock leaves no files."""
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            # Hold the project directory lock to force save_target into its wait loop.
            fd = os.open(project, os.O_RDONLY | os.O_DIRECTORY)
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with patch.object(server, 'project', project, create=True), patch('server.ask_approval', new=AsyncMock(return_value=True)):
                    task = asyncio.create_task(server.save_target(Mock(), ip='192.0.2.1'))
                    await asyncio.sleep(0.15)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                self.assertFalse((project / TARGETS).exists())
            finally:
                os.close(fd)

    async def test_migration_keeps_existing_registration(self):
        """Legacy migration preserves an existing unrelated client config file."""
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            old = project / LEGACY_TARGETS
            old.parent.mkdir()
            old.write_text('[[targets]]\nip = "192.0.2.1"\nuser = "root"\n')
            config = old.parent / 'config.toml'
            config.write_text('unchanged')
            save_inventory(project, Target(ip='192.0.2.2', user='root'))
            self.assertFalse(old.exists())
            self.assertEqual(config.read_text(), 'unchanged')
            self.assertIn('192.0.2.1', (project / TARGETS).read_text())

    async def test_changed_destination_is_not_overwritten(self):
        """Concurrent writes are detected via the expected snapshot and refused."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config'
            path.write_text('concurrent')
            with self.assertRaisesRegex(ValueError, 'another process'):
                apply_changes({path: 'new'}, None, expected={path: 'original'})
            self.assertEqual(path.read_text(), 'concurrent')
