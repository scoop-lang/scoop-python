import asyncio
import os
import select
import signal
import subprocess
import sys
import termios
import unittest

import python_io as lib


class TerminalTest(unittest.TestCase):
    backend = asyncio

    def test_child_io_resize_exit_and_cancel_wait(self):
        output = self.backend.run(asyncio.wait_for(lib.child(), 10))
        self.assertIn(b"21 59", output)
        self.assertIn(b"done", output)

    def test_terminal_resize_input_and_mode_restoration(self):
        master, slave = os.openpty()
        try:
            termios.tcsetwinsize(slave, (24, 80))
            before = termios.tcgetattr(slave)
            code = (
                f"import {self.backend.__name__} as backend, python_io\n"
                "print(backend.run(python_io.terminal()))"
            )
            with subprocess.Popen(
                [sys.executable, "-c", code],
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as child:
                try:
                    self.assertTrue(select.select([master], [], [], 7)[0])
                    self.assertEqual(os.read(master, 1), b"R")
                    termios.tcsetwinsize(slave, (23, 91))
                    os.kill(child.pid, signal.SIGWINCH)
                    os.write(master, b"x")
                    out, err = child.communicate(timeout=7)
                    self.assertEqual(child.returncode, 0, err)
                    self.assertEqual(out.strip(), b"True", err)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.communicate()
            after = termios.tcgetattr(slave)
            if sys.platform == "darwin":
                # Restoring ICANON sets Darwin's pending-input indicator.
                after[3] &= ~termios.PENDIN
                before[3] &= ~termios.PENDIN
            self.assertEqual(after, before)
        finally:
            os.close(master)
            os.close(slave)
