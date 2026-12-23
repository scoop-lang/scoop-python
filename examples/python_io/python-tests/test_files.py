import asyncio
import os
import sys
import tempfile
import threading
import unittest
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch

import python_io as lib


class FilesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    async def test_directory_file_options_metadata_and_move(self):
        raw = b"\xff" if sys.platform == "linux" else os.fsencode("目录")
        path = os.fsencode(self.root) + b"/first/" + raw
        self.assertEqual(await lib.files(path, b"abc\x00def"), b"abc\x00de")
        self.assertEqual(os.listdir(path), [])
        self.assertEqual(os.stat(path).st_mode & 0o077, 0)
        self.assertEqual((self.root / "first").stat().st_mode & 0o077, 0)

    async def test_follow_links_and_native_errors(self):
        file = self.root / "target"
        file.touch()
        link = self.root / "link"
        link.symlink_to(file)
        self.assertTrue(await lib.symlink(bytes(link)))
        self.assertTrue(await lib.missing(bytes(self.root / "missing")))

    async def cancel_worker(self, action, obj, attribute, select):
        original = getattr(obj, attribute)
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()

        def delayed(*args, **kwargs):
            result = original(*args, **kwargs)
            if select(*args, **kwargs):
                loop.call_soon_threadsafe(started.set)
                release.wait(5)
            return result

        with patch.object(obj, attribute, delayed):
            task = asyncio.create_task(action)
            try:
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                await asyncio.sleep(0.01)
                self.assertFalse(task.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_worker_reply_keeps_the_callers_context(self):
        key = ContextVar("request", default=None)
        path = self.root / "data"
        path.write_bytes(b"hello")

        async def reader(tag):
            key.set(tag)
            results = []
            await lib.slowRead(bytes(path), lambda n: results.append((n, key.get())))
            return results

        results = await asyncio.gather(reader("a"), reader("b"))
        self.assertEqual(results, [[(5, "a")], [(5, "b")]])

    async def test_cancel_running_read_commits_exact_prefix(self):
        path = self.root / "data"
        path.write_bytes(b"hello")
        committed = []
        await self.cancel_worker(
            lib.slowRead(bytes(path), committed.append), os, "read", lambda fd, count: count == 413
        )
        self.assertEqual(committed, [5])

    async def test_cancel_late_temp_closes_and_unlinks(self):
        await self.cancel_worker(
            lib.temporary(bytes(self.root)),
            tempfile,
            "mkstemp",
            lambda **kwargs: kwargs.get("dir") == bytes(self.root),
        )
        self.assertEqual(list(self.root.iterdir()), [])
