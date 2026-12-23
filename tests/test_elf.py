import os
import platform
import subprocess
import sys
import tempfile
import unittest
from ctypes.util import find_library
from pathlib import Path
from unittest.mock import patch

from scoop_python.native import collect


@unittest.skipUnless(sys.platform == "linux", "native ELF wheels")
class ElfWheelTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.output = self.work / "output"
        self.output.mkdir()
        self.runtime = self.library("libscoop_runtime.so")
        self.target = f"{platform.machine()}-unknown-linux-gnu"

    def library(self, name, *inputs, source="", runpath=None):
        path = self.output / name
        command = ["cc", "-shared", "-fPIC", f"-Wl,-soname,{path.name}", "-Wl,--no-as-needed"]
        if runpath is not None:
            command.append(f"-Wl,-rpath,{runpath}")
        subprocess.run(
            [*command, "-x", "c", "-", "-x", "none", *inputs, "-o", path],
            input=source,
            text=True,
            check=True,
        )
        return path

    def bundle(self, root):
        package = Path(tempfile.mkdtemp(dir=self.work))
        runtime, tag = collect(root, self.target, package)
        self.assertEqual(runtime, self.runtime.name)
        self.assertEqual(tag, f"linux_{platform.machine()}")
        return package / "_native"

    def test_recursive_private_libraries_and_system_dependency(self):
        leaf = self.library("libleaf.so", source="int value(void) { return 40; }")
        helper = self.library(
            "libhelper.so",
            leaf,
            "-l:libz.so.1",
            "-Wl,--disable-new-dtags",
            source="extern int value(void); int compute(void) { return value() + 2; }",
            runpath="${ORIGIN}",
        )
        self.library("libunused.so")
        root = self.library("libdemo.so", self.runtime, helper, runpath="$ORIGIN")
        native = self.bundle(root)
        self.assertEqual(
            set(native.iterdir()), {native / p.name for p in (root, self.runtime, helper, leaf)}
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                "import ctypes, sys; assert ctypes.CDLL(sys.argv[1]).compute() == 42",
                native / root.name,
            ],
            check=True,
            cwd=self.work,
        )

    def test_runtime_shares_system_gtk_in_both_load_orders(self):
        gtk = find_library("gtk-4")
        if not gtk:
            self.skipTest("GTK 4 is not installed")
        self.library(self.runtime.name, f"-l:{gtk}", runpath="$ORIGIN")
        root = self.library("libdemo.so", self.runtime, runpath="$ORIGIN")
        native = self.bundle(root)
        self.assertEqual({p.name for p in native.iterdir()}, {root.name, self.runtime.name})
        for library in (root, self.runtime):
            self.assertEqual((native / library.name).read_bytes(), library.read_bytes())

        # Compare the loaded libraries without opening a display. Each order
        # needs a fresh process because the loader reuses previously loaded DSOs.
        check = """
import ctypes
import sys

first, second = map(ctypes.CDLL, sys.argv[1:])
assert first.gtk_get_major_version() == second.gtk_get_major_version() == 4
for symbol in ("gtk_get_major_version", "pango_font_map_get_type"):
    a = ctypes.cast(getattr(first, symbol), ctypes.c_void_p).value
    b = ctypes.cast(getattr(second, symbol), ctypes.c_void_p).value
    assert a == b, f"two copies of {symbol}"
"""
        packaged = native / root.name
        for first, second in ((gtk, packaged), (packaged, gtk)):
            with self.subTest(first=first):
                subprocess.run(
                    [sys.executable, "-I", "-S", "-c", check, first, second],
                    check=True,
                    cwd=self.work,
                )

    def test_local_copy_precedes_system_library_of_same_name(self):
        private = self.library("libz.so.1")
        root = self.library("libdemo.so", private, runpath="$ORIGIN")
        self.assertEqual((self.bundle(root) / private.name).read_bytes(), private.read_bytes())

    def test_environment_only_library_is_missing(self):
        from auditwheel.lddtree import load_ld_paths

        host = self.work / "extras"
        host.mkdir()
        library = self.library(host / "libscoopy_private.so")
        root = self.library("libdemo.so", library, runpath="$ORIGIN")
        env = {"LD_LIBRARY_PATH": str(host), "AUDITWHEEL_LD_LIBRARY_PATH": str(host)}
        load_ld_paths.cache_clear()
        self.addCleanup(load_ld_paths.cache_clear)
        with (
            patch.dict(os.environ, env),
            self.assertRaisesRegex(ValueError, "libdemo.so: cannot bundle libscoopy_private.so"),
        ):
            self.bundle(root)

    def test_invalid_search_paths(self):
        for runpath in (None, "/tmp/build", "$ORIGIN:/usr/lib"):
            with self.subTest(runpath=runpath), self.assertRaisesRegex(ValueError, r"\$ORIGIN"):
                self.bundle(self.library("libdemo.so", self.runtime, runpath=runpath))
        with self.assertRaisesRegex(ValueError, r"\$ORIGIN"):
            self.bundle(self.library("libsystemonly.so", "-l:libz.so.1", runpath="/tmp/build"))

    def test_absolute_dependency_is_rejected(self):
        library = self.library("libbad.so", "-Wl,-soname,/tmp/libbad.so")
        root = self.library("libdemo.so", library, runpath="$ORIGIN")
        with self.assertRaisesRegex(ValueError, "DT_NEEDED.*libbad.so"):
            self.bundle(root)

    @staticmethod
    def change_architecture(path):
        # Change e_machine to the other supported 64-bit architecture.
        other = 183 if platform.machine() == "x86_64" else 62
        with path.open("r+b") as library:
            library.seek(18)
            library.write(other.to_bytes(2, "little"))

    def test_mismatched_local_architecture(self):
        private = self.library("libprivate.so")
        root = self.library("libdemo.so", private, runpath="$ORIGIN")
        self.change_architecture(private)
        with self.assertRaisesRegex(ValueError, "libprivate.so: expected"):
            self.bundle(root)

    def test_incompatible_system_library_does_not_satisfy_import(self):
        from auditwheel.lddtree import load_ld_paths
        from auditwheel.libc import Libc

        library = self.library(self.work / "libscoopy_host.so")
        root = self.library("libdemo.so", library)
        self.change_architecture(library)
        paths = {"conf": [str(self.work), *load_ld_paths(Libc.GLIBC)["conf"]]}
        with (
            patch("scoop_python.elf.load_ld_paths", return_value=paths),
            self.assertRaisesRegex(ValueError, "cannot bundle libscoopy_host.so"),
        ):
            self.bundle(root)
