import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

CALC = Path(__file__).resolve().parents[1] / "examples" / "calc"


class WheelTest(unittest.TestCase):
    def test_native_wheel(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            project = shutil.copytree(
                CALC, work / "project", ignore=shutil.ignore_patterns("target", "dist", "Cone.lock")
            )
            subprocess.run(
                ["scoop-python", "build", project, "--no-isolation", "-o", work],
                check=True,
                cwd=work,
            )
            [wheel] = work.glob("scoop_example_calc-*.whl")
            self.assertIn("-py3-none-", wheel.name)
            self.assertTrue(wheel.name.endswith(f"_{platform.machine()}.whl"))
            with zipfile.ZipFile(wheel) as archive:
                members = archive.namelist()
                [metadata] = [n for n in members if n.endswith(".dist-info/WHEEL")]
                self.assertIn(b"Root-Is-Purelib: false", archive.read(metadata))
                self.assertIn(
                    b"def add(arg0: int, arg1: int, /) -> int",
                    archive.read("scoop_calc/__init__.pyi"),
                )
                self.assertIn("scoop_calc/py.typed", members)
                self.assertIn("scoop_calc/_native/LICENSE-MIT", members)
                self.assertTrue(any("libscoop_runtime." in n for n in members))
                self.assertFalse(
                    any(n.endswith((".slib", ".scoop", ".h", ".lock")) for n in members)
                )
                archive.extractall(work / "installed")

            env = dict(os.environ)
            for key in ("SCOOP_SYSROOT", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH"):
                env.pop(key, None)
            # No build backend, site-packages, source directory, or SDK on sys.path.
            subprocess.run(
                [sys.executable, "-I", "-S", "-c", RUN_EXAMPLE, str(work / "installed")],
                check=True,
                cwd=work,
                env=env,
            )


RUN_EXAMPLE = """
import sys
import unittest
sys.path.insert(0, sys.argv[1])
import scoop_calc as calc

test = unittest.TestCase()
test.assertEqual(calc.add(19, 23), 42)
test.assertEqual(calc.scale(2.5), 1.25)
test.assertIs(calc.invert(False), True)
test.assertIs(calc.is_positive(-(2**63)), False)
test.assertIs(calc.is_positive(2**63-1), True)
test.assertIsNone(calc.nothing())
test.assertRaises(TypeError, calc.add, True, 23)
test.assertRaises(TypeError, calc.add, arg0=1, arg1=2)
test.assertRaises(TypeError, calc.invert, 1)
test.assertRaises(TypeError, calc.scale, "1")
test.assertRaises(OverflowError, calc.add, 2**31, 0)
test.assertRaises(OverflowError, calc.is_positive, -(2**63)-1)
"""
