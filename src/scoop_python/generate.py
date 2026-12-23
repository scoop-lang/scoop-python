"""Emit a consumer Cone, wrappers and type stubs from the same selected overloads."""

import shutil
from pathlib import Path

from ._wire import _BYTES, _LISTS, _MAPS, _SETS
from .model import _CALLBACKS, scoop_type


def _read(spec, source="input"):
    expr = _expression(spec, source)
    # Tuple inference otherwise embeds ArrayList where the declared element is List.
    if spec[0] in {
        "Collection",
        "List",
        "MutableList",
        "Map",
        "MutableMap",
        "Set",
        "MutableSet",
        "Option",
    }:
        return f"typed<{scoop_type(spec)}>({expr})"
    return expr


def _expression(spec, source):
    name, *args = spec
    conversions = {"Int8": "Byte", "Int16": "Short", "UInt8": "UByte", "UInt16": "UShort"}
    if name == "Unit":
        return "Unit"
    if name == "Boolean":
        return f"{source}.word() != 0uL"
    if name == "Char":
        return f"{source}.word().toInt().toChar()"
    if name in ("Float", "Double"):
        return f"{name}.fromBits({source}.word().to{'Int' if name == 'Float' else 'Long'}())"
    if name == "String":
        return f"{source}.string()"
    if name == "Option":
        return f"if ({source}.word() == 0uL) None else Some({_read(args[0], source)})"
    if name == "Tuple":
        return "(" + ", ".join(_read(t, source) for t in args) + ")"
    if name == "ArrayDeque":
        return f"readDeque<{scoop_type(args[0])}>({source}) {{ {_read(args[0], source)} }}"
    if name in _LISTS:
        suffix = {"Array": ".toArray()", "MutableArray": ".toMutableArray()"}.get(name, "")
        if spec in _BYTES:
            method = "bytes" if args[0] == ("Int8",) else "unsignedBytes"
            return f"{source}.{method}()" + (suffix if name == "MutableArray" else "")
        return f"{source}.list<{scoop_type(args[0])}> {{ {_read(args[0], source)} }}{suffix}"
    if name in _SETS | _MAPS:
        container = "Map" if name in _MAPS else "Set"
        impl = name if name.startswith(("Linked", "Hash")) else "LinkedHash" + container
        params = ", ".join(map(scoop_type, args))
        read = ", ".join(_read(t, source) for t in args)
        if name in _MAPS:
            return (
                f"readMap<{params}, {impl}<{params}>>({source}, {impl}<{params}>()) {{ ({read}) }}"
            )
        return f"readSet<{params}, {impl}<{params}>>({source}, {impl}<{params}>()) {{ {read} }}"
    return f"{source}.word().to{conversions.get(name, name)}()"


def _write(spec, value, depth=0):
    name, *args = spec
    local = f"element{depth}"
    if name == "Unit":
        return []
    if name == "Boolean":
        return [f"out.word(if ({value}) 1uL else 0uL)"]
    if name == "String":
        return [f"out.string({value})"]
    if name == "Tuple":
        return [
            line for i, t in enumerate(args, 1) for line in _write(t, f"{value}._{i}", depth + 1)
        ]
    if name == "Option":
        return [
            f"when ({value}) {{",
            "case None -> out.word(0uL)",
            f"case Some(val {local}) -> {{",
            "out.word(1uL)",
            *_write(args[0], local, depth + 1),
            "}",
            "}",
        ]
    if name in _LISTS | _SETS | _MAPS:
        if spec in _BYTES:
            method = "bytes" if args[0] == ("Int8",) else "unsignedBytes"
            return [f"out.{method}({value})"]
        body = (
            _write(args[0], local + ".key", depth + 1)
            + _write(args[1], local + ".value", depth + 1)
            if name in _MAPS
            else _write(args[0], local, depth + 1)
        )
        return [f"out.word({value}.size.toULong())", f"for ({local} in {value}) {{", *body, "}"]
    extra = ".code" if name == "Char" else ".toBits()" if name in ("Float", "Double") else ""
    return [f"out.word({value}{extra}.toULong())"]


def _callback(spec, index):
    kind, *params, ret = spec
    args = [f"a{i}" for i in range(len(params))]
    lines = ["{" + (", ".join(args) + " ->" if args else ""), "val out = Writer()"]
    for name, t in zip(args, params, strict=True):
        lines.extend(_write(t, name))
    method = "awaitCall" if kind == "Suspend" else "call"
    binding = "" if ret == ("Unit",) else "val response = "
    lines.append(f"{binding}channel.{method}({index}, out)")
    lines.extend([_read(ret, "response"), "}"])
    return "\n".join(lines)


def _input_type(param):
    # Python packs *args into a sequence of elements, even for byte varargs.
    if param.calling == "vararg":
        return ("ArrayList", param.spec[1])
    return param.spec


def _function(f, index, alias):
    prefix = "suspend " if f.suspend else ""
    lines = [
        *(["context(loop: EventLoop)"] if f.io else []),
        f"private {prefix}fun wrap{index}(input: Reader, channel: Channel): Writer {{",
        "val count = input.word().toInt()",
    ]
    required = sum(p.calling != "default" for p in f.params)
    for i, p in enumerate(f.params):
        if i >= required:
            break
        value = _callback(p.spec, i) if p.spec[0] in _CALLBACKS else _read(_input_type(p))
        if p.calling == "vararg":
            value += ".toArray()"
        lines.append(f"val v{i}: {scoop_type(p.spec)} = {value}")
    binding = "" if f.result == ("Unit",) else f"val result: {scoop_type(f.result)} = "
    lines.append(binding + "when (count) {")
    for count in range(required, len(f.params) + 1):
        args = []
        for i, p in enumerate(f.params[:count]):
            if i < required:
                args.append(("*" if p.calling == "vararg" else "") + f"v{i}")
            else:
                args.append(_callback(p.spec, i) if p.spec[0] in _CALLBACKS else _read(p.spec))
        lines.append(f"case {count} -> {alias}({', '.join(args)})")
    lines.extend(
        [
            'else -> throw IllegalArgumentException(Some("wrong argument count"))',
            "}",
            "val out = Writer()",
            *_write(f.result, "result"),
            "return out",
            "}",
        ]
    )
    return "\n".join(lines)


def _uses_collections(spec):
    return spec[0] in _MAPS | _SETS | {"ArrayDeque"} or any(
        _uses_collections(arg) for arg in spec[1:]
    )


def write_cone(src, selected, *, python_io=False):
    templates = Path(__file__).with_name("templates")
    files = ["values", "channel"]
    imports = ["package scoopy.bridge", ""]
    if any(f.io for f in selected):
        imports.append("import scoop.asyncio.EventLoop")
        if not python_io:
            files.extend(["io", "host"])
    if python_io:
        for template in (templates / "python").glob("*.scoop"):
            shutil.copyfile(template, src / template.name)
        shutil.copyfile(templates / "python/terminal.c", src.parent / "terminal.c")
        with (src.parent / "Cone.toml").open("a", encoding="utf-8") as manifest:
            manifest.write('[[native.sources]]\npath = "terminal.c"\n')
    if python_io or any(f.suspend and not f.io for f in selected):
        files.append("executor")
    if any(_uses_collections(t) for f in selected for t in (f.result, *(p.spec for p in f.params))):
        files.append("collections")
        imports.append("import scoop.collections.*")
    for name in files:
        shutil.copyfile(templates / f"{name}.scoop", src / f"{name}.scoop")
    aliases = {}
    body = []
    cases = []
    for i, f in enumerate(selected):
        if f.path not in aliases:
            aliases[f.path] = f"bound{i}"
            imports.append(f"import {f.path} as bound{i}")
        body.append(_function(f, i, aliases[f.path]))
        call = f"wrap{i}(input, channel)"
        expr = f"launchCall(channel) {{ {call} }}" if f.suspend else f"channel.finish(0, {call})"
        if python_io and f.suspend:
            expr = f"launchPython(channel) {{ loop -> context(loop) {{ {call} }} }}"
        elif f.io:
            expr = f"launchIo(channel) {{ loop -> context(loop) {{ {call} }} }}"
        cases.append(f"case {i} -> {expr}")
    body.extend(
        [
            """@Export(abi = "c", name = "scoopy_start")
public fun start(index: Int, pointer: Ptr<Byte>, size: Long, output: Output, request: Request) {
    val channel = Channel(output, request)
    try {
        val input = receive(pointer, size)
        when (index) {""",
            *cases,
            """else -> throw IllegalArgumentException(Some("unknown function"))
        }
    } catch (error: Throwable) {
        channel.fail(error)
    }
}""",
        ]
    )
    (src / "bridge.scoop").write_text("\n".join(imports + [""] + body) + "\n", encoding="utf-8")


def write_python(package, library, runtime, selected, *, python_io=False):
    imports = [
        "from __future__ import annotations",
        "from collections import deque",
        "from collections.abc import Awaitable, Callable",
    ]
    code = [
        *imports,
        "from ._bridge import Bridge as _Bridge, ScoopError as ScoopError, _MISSING",
        f"_bridge = _Bridge({library!r}, {runtime!r})",
        f"__all__ = {[f.name for f in selected]!r}",
    ]
    stubs = [*imports, "class ScoopError(RuntimeError): ..."]
    if python_io:
        for name in ("_asyncio.py", "_descriptors.py", "_files.py"):
            shutil.copyfile(Path(__file__).with_name(name), package / name)
    elif any(f.io for f in selected):
        shutil.copyfile(Path(__file__).with_name("_host.py"), package / "_host.py")
        code.extend(
            [
                "from ._host import run as _run",
                "__all__.append('run_with_scoop')",
                "",
                "def run_with_scoop(main):",
                "    return _run(_bridge.module, main)",
            ]
        )
        stubs.extend(
            [
                "from typing import TypeVar",
                "_T = TypeVar('_T')",
                "def run_with_scoop(main: Callable[[], Awaitable[_T]]) -> _T: ...",
            ]
        )
    for i, f in enumerate(selected):
        values = "".join(p.name + "," for p in f.params)
        specs = tuple(_input_type(p) for p in f.params)
        invoke = "await _bridge.invoke_async" if f.suspend else "_bridge.invoke"
        code.extend(
            [
                "",
                f.signature() + ":",
                f"    return {invoke}({i}, {specs!r}, {f.result!r}, ({values}))",
            ]
        )
        stubs.append(f.signature(stub=True) + ": ...")
    for file, lines in (("__init__.py", code), ("__init__.pyi", stubs)):
        text = "\n".join(lines) + "\n"
        compile(text, file, "exec")
        (package / file).write_text(text, encoding="utf-8")
    (package / "py.typed").touch()
    for name in ("_bridge.py", "_wire.py"):
        shutil.copyfile(Path(__file__).with_name(name), package / name)
