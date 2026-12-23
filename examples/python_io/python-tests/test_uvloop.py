"""Run the installed wheel's full I/O suite on uvloop as well as asyncio."""

import asyncio
import unittest

import test_files
import test_loop
import test_terminal
import uvloop


class UvloopCase:
    loop_factory = staticmethod(uvloop.new_event_loop)

    if not hasattr(unittest.IsolatedAsyncioTestCase, "loop_factory"):
        # CPython 3.11 and 3.12 construct Runner without a loop_factory.
        def _setupAsyncioRunner(self):
            self._asyncioRunner = asyncio.Runner(debug=True, loop_factory=self.loop_factory)

    async def asyncSetUp(self):
        self.assertIsInstance(asyncio.get_running_loop(), uvloop.Loop)
        await super().asyncSetUp()


class UvloopFilesTest(UvloopCase, test_files.FilesTest):
    pass


class UvloopPythonLoopTest(UvloopCase, test_loop.PythonLoopTest):
    pass


class UvloopTerminalTest(test_terminal.TerminalTest):
    backend = uvloop
