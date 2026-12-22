"""Collect the libraries in the driver's deployment directory for a native wheel."""

import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

_ELF_SYSTEM = {
    "libc.so.6",
    "libm.so.6",
    "libpthread.so.0",
    "libdl.so.2",
    "librt.so.1",
    "libgcc_s.so.1",
    "libstdc++.so.6",
    "ld-linux-x86-64.so.2",
    "ld-linux-aarch64.so.1",
}


def _output(*args: str | Path) -> str:
    return subprocess.check_output(args, text=True, env={**os.environ, "LC_ALL": "C"})


def _macho(file: Path, machine: str) -> tuple[list[str], tuple[int, int]]:
    if _output("lipo", "-archs", file).strip() != machine:
        raise ValueError(f"{file}: expected a single {machine} architecture")
    version = re.search(r"\bminos\s+(\d+)\.(\d+)", _output("otool", "-l", file))
    if version is None:
        raise ValueError(f"{file}: no macOS deployment target")
    deps = []
    for line in _output("otool", "-L", file).splitlines()[1:]:
        name = line.strip().split(" (compatibility version", 1)[0]
        if name.startswith(("/usr/lib/", "/System/Library/")):
            continue
        if not name.startswith("@loader_path/"):
            raise ValueError(f"{file}: expected a loader-relative dependency, found {name}")
        deps.append(name.removeprefix("@loader_path/"))
    return deps, (int(version[1]), int(version[2]))


def _elf(file: Path, machine: str) -> list[str]:
    info = _output("readelf", "-hdW", file)
    architecture = {"aarch64": "AArch64", "x86_64": "Advanced Micro Devices X86-64"}[machine]
    if not re.search(r"Machine:\s+" + re.escape(architecture) + r"\s*$", info, re.M):
        raise ValueError(f"{file}: expected {machine}")
    needed = re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", info)
    deps = [name for name in needed if name not in _ELF_SYSTEM]
    search = re.findall(r"\((?:RUNPATH|RPATH)\).*?\[(.*?)\]", info)
    if deps and search not in (["$ORIGIN"], ["${ORIGIN}"]):
        raise ValueError(f"{file}: local shared libraries require $ORIGIN, found {search}")
    return deps


def collect(root: Path, target: str, package: Path) -> tuple[str, str]:
    machine = platform.machine()
    if sys.platform == "darwin" and machine in {"arm64", "x86_64"}:
        arch = "aarch64" if machine == "arm64" else machine
        expected, suffix = f"{arch}-apple-darwin", "dylib"
    elif sys.platform == "linux" and machine in {"aarch64", "x86_64"}:
        expected, suffix = f"{machine}-unknown-linux-gnu", "so"
    else:
        raise ValueError(f"Unsupported build host {sys.platform}/{machine}")
    if target != expected:
        raise ValueError(f"Expected a native {expected} build, got {target}")

    runtime = f"libscoop_runtime.{suffix}"
    native = package / "_native"
    native.mkdir(parents=True)
    minimum = (0, 0)
    seen = set()
    pending = [root, root.parent / runtime]
    while pending:
        file = pending.pop()
        if file in seen:
            continue
        seen.add(file)
        if sys.platform == "darwin":
            deps, version = _macho(file, machine)
            minimum = max(minimum, version)
        else:
            deps = _elf(file, machine)
        for name in deps:
            dependency = file.parent / name
            if Path(name).name != name or not dependency.is_file():
                raise ValueError(f"{file}: cannot bundle {name}")
            pending.append(dependency)
        shutil.copy2(file, native / file.name)

    if sys.platform == "darwin":
        major, minor = minimum
        # macOS wheels from 11 on use a major.0 tag. Do not lower a required minor.
        if major >= 11 and minor:
            major, minor = major + 1, 0
        return runtime, f"macosx_{major}_{minor}_{machine}"
    return runtime, f"linux_{machine}"
