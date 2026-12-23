"""Value conversions shared by generated functions and callbacks."""

import struct
from collections import deque
from collections.abc import Mapping, Sequence

_INTEGERS = {
    "Int8": (8, True),
    "Int16": (16, True),
    "Int": (32, True),
    "Long": (64, True),
    "UInt8": (8, False),
    "UInt16": (16, False),
    "UInt": (32, False),
    "ULong": (64, False),
}
_LISTS = {"Array", "MutableArray", "ArrayList", "List", "MutableList", "Collection", "ArrayDeque"}
_SETS = {"Set", "MutableSet", "HashSet", "LinkedHashSet"}
_MAPS = {"Map", "MutableMap", "HashMap", "LinkedHashMap"}
_BYTES = {
    ("Array", ("Int8",)),
    ("Array", ("UInt8",)),
    ("MutableArray", ("Int8",)),
    ("MutableArray", ("UInt8",)),
}


def word(value):
    return value.to_bytes(8, "little", signed=value < 0)


def blob(value):
    return word(len(value)) + value


def encode(spec, value):
    name, *args = spec
    if name in _INTEGERS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"expected an integer for {name}")
        width, signed = _INTEGERS[name]
        bound = 1 << (width - signed)
        if not (-(bound if signed else 0) <= value < bound):
            raise OverflowError(f"{value} does not fit in {name}")
        return word(int(value))
    if name == "Unit":
        if value is not None:
            raise TypeError("expected None for Unit")
        return b""
    if name == "Boolean":
        if not isinstance(value, bool):
            raise TypeError("expected bool")
        return word(value)
    if name in ("Float", "Double"):
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            raise TypeError(f"expected a real number for {name}")
        return struct.pack("<f4x" if name == "Float" else "<d", value)
    if name == "Char":
        if not isinstance(value, str) or len(value) != 1 or 0xD800 <= ord(value) <= 0xDFFF:
            raise TypeError("expected one Unicode scalar for Char")
        return word(ord(value))
    if name == "String" or spec in _BYTES:
        if name == "String":
            if not isinstance(value, str):
                raise TypeError("expected str")
            data = value.encode("utf-8")
        else:
            if not isinstance(value, (bytes, bytearray, memoryview)):
                raise TypeError("expected bytes, bytearray or memoryview")
            data = bytes(value)
        return blob(data)
    if name == "Option":
        return word(0) if value is None else word(1) + encode(args[0], value)
    if name == "Tuple":
        if not isinstance(value, tuple) or len(args) != len(value):
            raise TypeError(f"expected a {len(args)}-tuple")
        return b"".join(encode(t, x) for t, x in zip(args, value, strict=True))
    if name in _MAPS:
        if not isinstance(value, Mapping):
            raise TypeError("expected a mapping")
        pairs = list(value.items())
        return word(len(pairs)) + b"".join(
            encode(args[0], k) + encode(args[1], v) for k, v in pairs
        )
    if name in _LISTS or name in _SETS:
        if name in _SETS:
            if not isinstance(value, (set, frozenset)):
                raise TypeError("expected set or frozenset")
        elif not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
            raise TypeError("expected a sequence")
        items = list(value)
        return word(len(items)) + b"".join(encode(args[0], x) for x in items)
    raise TypeError(f"unsupported Scoop value {name}")


class Reader:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def take(self, count):
        start = self.offset
        self.offset += count
        if self.offset > len(self.data):
            raise ValueError("truncated Scoop result")
        return self.data[start : self.offset]

    def word(self, signed=False):
        return int.from_bytes(self.take(8), "little", signed=signed)

    def read(self, spec):
        name, *args = spec
        if name == "Unit":
            return None
        if name in _INTEGERS:
            return self.word(_INTEGERS[name][1])
        if name == "Boolean":
            return bool(self.word())
        if name == "Char":
            return chr(self.word())
        if name in ("Float", "Double"):
            return struct.unpack("<f4x" if name == "Float" else "<d", self.take(8))[0]
        if name == "String":
            return self.take(self.word()).decode("utf-8")
        if spec in _BYTES:
            value = self.take(self.word())
            return bytearray(value) if name == "MutableArray" else value
        if name == "Option":
            return self.read(args[0]) if self.word() else None
        if name == "Tuple":
            return tuple(self.read(t) for t in args)
        if name in _MAPS:
            return {self.read(args[0]): self.read(args[1]) for _ in range(self.word())}
        if name in _LISTS or name in _SETS:
            values = [self.read(args[0]) for _ in range(self.word())]
            if name == "ArrayDeque":
                return deque(values)
            return set(values) if name in _SETS else values
        raise TypeError(f"unsupported Scoop value {name}")

    def finish(self):
        if self.offset != len(self.data):
            raise ValueError("unconsumed bytes in Scoop result")


def decode(spec, data):
    reader = Reader(data)
    value = reader.read(spec)
    reader.finish()
    return value
