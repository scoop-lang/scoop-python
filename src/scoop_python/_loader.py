"""Runtime copied into a generated wheel. Only the Python standard library is required."""

import ctypes as ct
import os
from pathlib import Path


class Module:
    def __init__(self, library, runtime):
        native = Path(__file__).resolve().parent / "_native"
        self.path = native / library
        self.handle = ct.c_void_p()
        try:
            self.runtime = ct.CDLL(str(native / runtime))
            load = self.runtime.scoop_module_load
            load.argtypes = [ct.c_char_p, ct.POINTER(ct.c_void_p)]
            load.restype = ct.c_int32
            self.symbol = self.runtime.scoop_module_symbol
            self.symbol.argtypes = [ct.c_void_p, ct.c_char_p]
            self.symbol.restype = ct.c_void_p
        except (OSError, AttributeError) as error:
            raise ImportError(f"Cannot load Scoop runtime for {self.path}: {error}") from error
        status = load(os.fsencode(self.path), ct.byref(self.handle))
        if status or not self.handle.value:
            raise ImportError(f"scoop_module_load({self.path}) returned status {status}")

    def bind(self, name, result, arguments):
        address = self.symbol(self.handle, name.encode("ascii"))
        if not address:
            raise ImportError(f"Missing Scoop C export {name!r} in {self.path}")
        restype = None if result == "None" else getattr(ct, result)
        return ct.CFUNCTYPE(
            restype, *(getattr(ct, arg) if isinstance(arg, str) else arg for arg in arguments)
        )(address)


def checked(value, kind):
    if kind == "c_bool":
        if not isinstance(value, bool):
            raise TypeError("expected bool")
    elif kind in ("c_float", "c_double"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("expected a real number")
    else:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("expected int")
        if getattr(ct, kind)(value).value != value:
            raise OverflowError(f"{value} does not fit in {kind}")
    return value
