"""Read the selected C declarations and emit Python callables and matching typing stubs."""

import ctypes
import keyword
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from clang import cindex

_RUNTIME = {"scoop_library_init", "scoop_module_start", "scoop_module_load", "scoop_module_symbol"}
_SCALARS = {
    "void": ("None", "None"),
    "_Bool": ("bool", "c_bool"),
    "float": ("float", "c_float"),
    "double": ("float", "c_double"),
    **{
        f"{sign}int{width}_t": ("int", f"c_{sign}int{width}")
        for sign in ("", "u")
        for width in (8, 16, 32, 64)
    },
}


def identifier(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isidentifier()
        or keyword.iskeyword(value)
        or value.startswith("_")
    ):
        raise ValueError(f"Expected a public Python identifier, got {value!r}")
    return value


@dataclass(frozen=True)
class Export:
    name: str
    result: str
    arguments: tuple[str, ...]

    def signature(self) -> str:
        params = [f"arg{i}: {_SCALARS[c][0]}" for i, c in enumerate(self.arguments)]
        if params:
            params.append("/")
        return f"def {self.name}({', '.join(params)}) -> {_SCALARS[self.result][0]}"


def declarations(header: Path, names: list[str]) -> list[Export]:
    if not isinstance(names, list) or not names:
        raise ValueError("exports must be a nonempty list of C export names")
    names = [identifier(name) for name in names]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate name in exports")
    if internal := _RUNTIME.intersection(names):
        raise ValueError(f"Runtime entry points cannot be exported: {sorted(internal)}")

    exports = _prototypes(header, names)
    for export in exports:
        for kind in (export.result, *export.arguments):
            if kind not in _SCALARS:
                raise ValueError(f"{export.name}: unsupported C type {kind!r}")
    return exports


def check_bridge(header, *, host):
    expected = [
        Export(
            "scoopy_start",
            "void",
            (
                "int32_t",
                "int8_t *",
                "int64_t",
                "void(int32_t,int8_t *,int64_t)",
                "void(int32_t,int32_t,uint64_t,int8_t *,int64_t)",
            ),
        ),
        Export("scoopy_resume", "void", ("uint64_t", "int32_t", "int8_t *", "int64_t")),
    ]
    if host:
        expected.append(Export("scoopy_host", "int32_t", ("int32_t", "int64_t()")))
    actual = _prototypes(header, [e.name for e in expected])
    if actual != expected:
        raise ValueError(f"{header}: unexpected generated C ABI: {actual}")


def _prototypes(header, names):
    resource = subprocess.check_output(["clang", "-print-resource-dir"], text=True).strip()
    args = ["-x", "c", "-std=c11", "-resource-dir", resource]
    if sys.platform == "darwin":
        args.extend(
            ["-isysroot", subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()]
        )
    unit = cindex.Index.create().parse(str(header), args=args)
    for diagnostic in unit.diagnostics:
        if diagnostic.severity >= cindex.Diagnostic.Error:
            raise ValueError(str(diagnostic))

    # Python's cindex binding does not expose this libclang query directly.
    convention = cindex.conf.lib.clang_getFunctionTypeCallingConv
    convention.argtypes = [cindex.Type]
    convention.restype = ctypes.c_uint
    found = {}
    for decl in unit.cursor.get_children():
        if decl.kind != cindex.CursorKind.FUNCTION_DECL or decl.spelling not in names:
            continue
        if not decl.location.file or Path(decl.location.file.name) != header:
            continue
        if (
            decl.type.kind != cindex.TypeKind.FUNCTIONPROTO
            or decl.type.is_function_variadic()
            or convention(decl.type) != 1
        ):
            raise ValueError(f"{decl.spelling}: expected a fixed cdecl prototype")
        result = decl.result_type.spelling

        def describe(t):
            if t.get_canonical().kind != cindex.TypeKind.POINTER:
                return t.spelling
            if t.kind == cindex.TypeKind.ELABORATED:
                t = t.get_declaration().underlying_typedef_type
            pointee = t.get_pointee()
            if pointee.kind != cindex.TypeKind.FUNCTIONPROTO:
                return t.spelling
            if pointee.is_function_variadic() or convention(pointee) != 1:
                raise ValueError("expected a fixed cdecl callback")
            return (
                pointee.get_result().spelling
                + "("
                + ",".join(a.spelling for a in pointee.argument_types())
                + ")"
            )

        arguments = tuple(describe(arg.type) for arg in decl.get_arguments())
        found[decl.spelling] = Export(decl.spelling, result, arguments)
    if missing := sorted(set(names) - found.keys()):
        raise ValueError(f"No matching C exports in {header}: {missing}")
    return [found[name] for name in names]


def generate(package: Path, library: str, runtime: str, exports: list[Export]) -> None:
    lines = [
        "from __future__ import annotations",
        "from ._loader import Module as _Module, checked as _checked",
        "",
        f"_module = _Module({library!r}, {runtime!r})",
        f"__all__ = {[entry.name for entry in exports]!r}",
    ]
    stubs = []
    for entry in exports:
        args = tuple(_SCALARS[c][1] for c in entry.arguments)
        signature = entry.signature()
        function = f"_c_{entry.name}"
        result = _SCALARS[entry.result][1]
        values = ", ".join(f"_checked(arg{i}, {typ!r})" for i, typ in enumerate(args))
        lines.extend(
            [
                "",
                f"{function} = _module.bind({entry.name!r}, {result!r}, {args!r})",
                "",
                f"{signature}:",
                f"    return {function}({values})",
            ]
        )
        stubs.append(f"{signature}: ...")
    (package / "__init__.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (package / "__init__.pyi").write_text("\n".join(stubs) + "\n", encoding="utf-8")
    (package / "py.typed").touch()
