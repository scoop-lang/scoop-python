"""Translate schema-1 public function signatures to supported value conversions."""

import keyword
from dataclasses import dataclass

from ._wire import _BYTES, _INTEGERS, _LISTS, _MAPS, _SETS
from .bindings import identifier

_SCALARS = {*_INTEGERS, "Float", "Double", "Boolean", "String", "Char"}
_CALLBACKS = {"Function", "Suspend"}


def scoop_type(spec):
    name, *args = spec
    if name == "Tuple":
        return "(" + ", ".join(map(scoop_type, args)) + ")"
    if name in _CALLBACKS:
        return (
            ("suspend " if name == "Suspend" else "")
            + "("
            + ", ".join(map(scoop_type, args[:-1]))
            + ") -> "
            + scoop_type(args[-1])
        )
    if not args:
        return name
    return f"{name}<" + ", ".join(map(scoop_type, args)) + ">"


def annotation(spec):
    name, *args = spec
    if name in _INTEGERS:
        return "int"
    if spec in _BYTES:
        return "bytes" if name == "Array" else "bytearray"
    if name == "Option":
        return annotation(args[0]) + " | None"
    if name == "ArrayDeque":
        return f"deque[{annotation(args[0])}]"
    if name in _CALLBACKS:
        result = annotation(args[-1])
        if name == "Suspend":
            result = f"Awaitable[{result}]"
        return "Callable[[" + ", ".join(map(annotation, args[:-1])) + "], " + result + "]"
    if args:
        container = (
            "tuple"
            if name == "Tuple"
            else "set"
            if name in _SETS
            else "dict"
            if name in _MAPS
            else "list"
        )
        return container + "[" + ", ".join(map(annotation, args)) + "]"
    return {
        "Unit": "None",
        "Float": "float",
        "Double": "float",
        "Boolean": "bool",
        "String": "str",
        "Char": "str",
    }[name]


def value_type(t, where, *, callback=False):
    kind = t["kind"]
    if kind == "unit":
        return ("Unit",)
    if kind == "tuple":
        return ("Tuple", *(value_type(item, where) for item in t["elements"]))
    if kind == "function" and callback and t["receiver"] is None:
        return (
            "Suspend" if t["suspend"] else "Function",
            *(value_type(p, where) for p in t["parameters"]),
            value_type(t["result"], where),
        )
    if kind != "nominal":
        raise ValueError(f"{where}: unsupported {kind} type")
    path = t["path"] or []
    name = path[-1] if path else None
    std = t["cone"].split(":")[:2] == ["scoop", "scoop.std"]
    if t["core"] and name in _SCALARS:
        return (name,)
    if (t["core"] and name in _LISTS | {"Option"}) or (
        std and name in _MAPS | _SETS | {"ArrayDeque"}
    ):
        args = tuple(value_type(item, where) for item in t["arguments"])
        if name == "Option" and args[0][0] in ("Option", "Unit"):
            raise ValueError(f"{where}: nested None values are ambiguous in Python")
        if name in _MAPS | _SETS and args[0][0] not in _SCALARS:
            raise ValueError(f"{where}: expected a scalar key")
        return (name, *args)
    raise ValueError(f"{where}: unsupported declaration {t['cone']} {'.'.join(path)}")


@dataclass(frozen=True)
class Parameter:
    name: str
    spec: tuple
    calling: str


@dataclass(frozen=True)
class Function:
    path: str
    name: str
    identity: tuple[str, str]
    params: tuple[Parameter, ...]
    result: tuple
    suspend: bool
    io: bool

    def signature(self, stub=False):
        parts = []
        for p in self.params:
            if p.calling == "vararg":
                parts.append(f"*{p.name}: {annotation(p.spec[1])}")
                continue
            text = f"{p.name}: {annotation(p.spec)}"
            if p.calling == "default":
                text += " = ..." if stub else " = _MISSING"
            parts.append(text)
        prefix = "async " if self.suspend else ""
        return f"{prefix}def {self.name}({', '.join(parts)}) -> {annotation(self.result)}"


def select(group, entry):
    path = group["path"]
    if isinstance(entry, str):
        entry = {"path": entry}
    if unknown := set(entry) - {"path", "name", "parameters", "id"}:
        raise ValueError(f"{path}: unknown export options {sorted(unknown)}")
    name = identifier(entry.get("name", path.split(".")[-1]))
    candidates = group["candidates"]
    if "id" in entry:
        candidates = [f for f in candidates if f["id"] == entry["id"]]
    if "parameters" in entry:

        def matches(f):
            try:
                return [
                    scoop_type(value_type(p["type"], path, callback=True)) for p in f["parameters"]
                ] == entry["parameters"]
            except ValueError:
                return False

        candidates = [f for f in candidates if matches(f)]
    if len(candidates) != 1:
        ids = [f["id"] for f in group["candidates"]]
        raise ValueError(
            f"{path}: expected one public overload, got {len(candidates)}. Select parameters or id from {ids}"
        )
    f = candidates[0]
    contexts = f["contextParameters"]
    loop = contexts[0]["type"] if len(contexts) == 1 else {}
    io = bool(
        f["suspend"]
        and loop.get("kind") == "nominal"
        and loop["cone"].split(":")[:2] == ["scoop", "scoop.asyncio"]
        and loop["path"]
        and loop["path"] == ["scoop", "asyncio", "EventLoop"]
    )
    for reason, invalid in (
        ("generic", f["typeParameters"]),
        ("receiver", f["receiver"] or f["owner"]["kind"] != "topLevel"),
        ("context", contexts and not io),
        ("unsafe", f["safety"] != "safe"),
    ):
        if invalid:
            raise ValueError(f"{path}: {reason} requires a concrete, safe top-level wrapper")
    params = []
    for i, p in enumerate(f["parameters"]):
        where = f"{path} parameter {p['name']}"
        spec = value_type(p["type"], where, callback=True)
        if spec[0] == "Suspend" and not f["suspend"]:
            raise ValueError(f"{where}: a suspend callback requires an async entry")
        if p["calling"] == "vararg" and (
            i != len(f["parameters"]) - 1 or p["omission"] != "emptyArray"
        ):
            raise ValueError(f"{where}: only final varargs without defaults are supported")
        if params and params[-1].calling == "default" and p["calling"] != "default":
            raise ValueError(f"{where}: only trailing default arguments can be omitted")
        # A shorter call could resolve to a different overload than the one
        # selected from the query. Require the full argument list in that case.
        calling = p["calling"]
        if calling == "default" and len(group["candidates"]) > 1:
            calling = "required"
        label = p["name"]
        while keyword.iskeyword(label) or any(previous.name == label for previous in params):
            label += "_"
        params.append(Parameter(identifier(label), spec, calling))
    return Function(
        path,
        name,
        (f["kind"], f["id"]),
        tuple(params),
        value_type(f["result"], f"{path} result"),
        f["suspend"],
        io,
    )


def functions(result, entries):
    if result["schema"] != 1:
        raise ValueError("expected scoop/exports schema 1")
    if entries == "*":
        entries = [g["path"] for g in result["items"]]
    selected = []
    for group, entry in zip(result["items"], entries, strict=True):
        if group["path"] != (entry if isinstance(entry, str) else entry["path"]):
            raise ValueError("scoop/exports returned a different import path")
        f = select(group, entry)
        if f.name in {
            "Callable",
            "Awaitable",
            "ScoopError",
            "run_with_scoop",
            "int",
            "float",
            "str",
            "bytes",
            "bytearray",
            "list",
            "deque",
            "dict",
            "tuple",
            "bool",
            "set",
        } or any(g.name == f.name for g in selected):
            raise ValueError(f"duplicate or reserved Python name {f.name}")
        selected.append(f)
    if not selected:
        raise ValueError("no public functions selected")
    return selected
