"""Separate wheel-local ELF dependencies from libraries supplied by the host."""

from pathlib import Path

from auditwheel.lddtree import load_ld_paths
from auditwheel.libc import Libc
from elftools.common.exceptions import ELFError
from elftools.elf.dynamic import DynamicTag
from elftools.elf.elffile import ELFFile


def _compatible(elf: ELFFile, machine: str) -> bool:
    return (
        elf.elfclass == 64
        and elf.little_endian
        and elf["e_type"] == "ET_DYN"
        and elf["e_machine"] == {"x86_64": "EM_X86_64", "aarch64": "EM_AARCH64"}[machine]
    )


def _system_library(name: str, machine: str) -> bool:
    # Only glibc's default and configured directories. The build process's
    # LD_LIBRARY_PATH and AUDITWHEEL_LD_LIBRARY_PATH are separate ("env").
    for directory in load_ld_paths(Libc.GLIBC)["conf"]:
        candidate = Path(directory) / name
        if not candidate.is_file():
            continue
        try:
            with candidate.open("rb") as stream:
                if _compatible(ELFFile(stream), machine):
                    return True
        except ELFError:
            # Linker scripts and libraries for other ABIs may share a name.
            continue
    return False


def _dynamic_tags(file: Path, machine: str) -> list[DynamicTag]:
    try:
        with file.open("rb") as stream:
            elf = ELFFile(stream)
            if not _compatible(elf, machine):
                raise ValueError(f"{file}: expected a 64-bit {machine} shared library")
            dynamic = next(elf.iter_segments(type="PT_DYNAMIC"), None)
            if dynamic is None:
                raise ValueError(f"{file}: missing ELF dynamic segment")
            return list(dynamic.iter_tags())
    except ELFError as error:
        raise ValueError(f"{file}: invalid ELF shared library: {error}") from error


def local_dependencies(file: Path, machine: str) -> list[str]:
    local = []
    search = []
    for tag in _dynamic_tags(file, machine):
        if tag.entry.d_tag == "DT_RUNPATH":
            search.append(tag.runpath)
        elif tag.entry.d_tag == "DT_RPATH":
            search.append(tag.rpath)
        elif tag.entry.d_tag == "DT_NEEDED":
            name = tag.needed
            if not name or Path(name).name != name:
                raise ValueError(f"{file}: expected a bare DT_NEEDED name, found {name!r}")
            if (file.parent / name).is_file():
                local.append(name)
            elif not _system_library(name, machine):
                raise ValueError(
                    f"{file}: cannot bundle {name}: no matching {machine} library "
                    "in the output or system library directories"
                )

    if (local or search) and search not in (["$ORIGIN"], ["${ORIGIN}"]):
        raise ValueError(
            f"{file}: expected $ORIGIN as the only library search path, found {search}"
        )
    return local
