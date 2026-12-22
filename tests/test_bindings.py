import tempfile
import unittest
from pathlib import Path

from scoop_python.bindings import declarations, identifier


class DeclarationsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.header = Path(folder.name) / "library.h"
        self.header.write_text(
            """#include <stdint.h>
            int32_t add(int32_t a, int32_t b);
            void reset(void);
            uint64_t positive(void);
            const char *unsupported(void);
            void log_line(int32_t level, ...);
            void __attribute__((ms_abi)) non_native(void);
            """,
            encoding="utf-8",
        )

    def test_only_selected_prototypes_in_config_order(self):
        exports = declarations(self.header, ["reset", "add", "positive"])
        self.assertEqual(
            [x.signature() for x in exports],
            [
                "def reset() -> None",
                "def add(arg0: int, arg1: int, /) -> int",
                "def positive() -> int",
            ],
        )

    def test_rejects_unavailable_or_unsafe_declarations(self):
        for names, message in [
            ([], "nonempty"),
            (["add", "add"], "Duplicate"),
            (["scoop_library_init"], "Runtime"),
            (["absent"], "No matching"),
            (["unsupported"], "unsupported C type"),
            (["log_line"], "fixed cdecl"),
            (["non_native"], "fixed cdecl"),
        ]:
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, message):
                declarations(self.header, names)

    def test_invalid_module_or_function_name(self):
        for value in ["", "class", "a.b", "__init__", "../scoop", "a-b", None]:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "identifier"):
                identifier(value)
