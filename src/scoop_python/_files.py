"""Blocking filesystem operations. Each worker owns one operation until its real return."""

import os
import stat
import tempfile

from ._wire import blob, word

_KINDS = (
    stat.S_IFREG,
    stat.S_IFDIR,
    stat.S_IFLNK,
    stat.S_IFBLK,
    stat.S_IFCHR,
    stat.S_IFIFO,
    stat.S_IFSOCK,
)


def _metadata(info):
    kind = stat.S_IFMT(info.st_mode)
    fields = [
        _KINDS.index(kind) if kind in _KINDS else 7,
        stat.S_IMODE(info.st_mode),
        info.st_size,
    ]
    for ns in (info.st_atime_ns, info.st_mtime_ns, info.st_ctime_ns):
        fields.extend(divmod(ns, 1_000_000_000))
    if hasattr(info, "st_birthtime_ns"):
        fields.extend(divmod(info.st_birthtime_ns, 1_000_000_000))
    elif hasattr(info, "st_birthtime"):
        fields.extend(divmod(round(info.st_birthtime * 1_000_000_000), 1_000_000_000))
    else:
        fields.extend((0, -1))
    return b"".join(map(word, fields))


def _flags(bits):
    # scoop.platform.native.fileOpenFlags has already checked conflicting options.
    flags = {1: os.O_RDONLY, 2: os.O_WRONLY, 3: os.O_RDWR}[bits & 3]
    if bits & 4:
        flags |= os.O_APPEND
    if bits & 8:
        flags |= os.O_CREAT
    if bits & 16:
        flags |= os.O_CREAT | os.O_EXCL
    if bits & 32:
        flags |= os.O_TRUNC
    return flags


def _mkdir(path, mode):
    # os.makedirs uses the default mode for parents. Scoop applies mode to all levels.
    try:
        os.mkdir(path, mode)
        return
    except FileNotFoundError:
        parent = os.path.dirname(path.rstrip(b"/"))
        if not parent or parent == path:
            raise
        _mkdir(parent, mode)
    except FileExistsError:
        if not stat.S_ISDIR(os.stat(path).st_mode):
            raise
        return
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        if not stat.S_ISDIR(os.stat(path).st_mode):
            raise


PATH_OPS = {"open", "directory", "temp", "stat", "delete", "mkdir"}


def path_op(name, args):
    path = args.take(args.word())
    if name == "open":
        return File(os.open(path, _flags(args.word()), args.word()))
    if name == "directory":
        return Directory(os.scandir(path))
    if name == "temp":
        parent, pattern = os.path.split(path)
        fd, temp = tempfile.mkstemp(dir=parent or b".", prefix=pattern[:-6])
        return File(fd, os.path.join(parent, os.path.basename(temp)))
    if name == "stat":
        return _metadata(os.stat(path, follow_symlinks=bool(args.word())))
    if name == "delete":
        try:
            os.unlink(path)
        except IsADirectoryError:
            os.rmdir(path)
        except PermissionError:
            # Darwin reports EPERM for unlink(directory).
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                raise
            os.rmdir(path)
    elif name == "mkdir":
        _mkdir(path, args.word())
    return b""


class File:
    def __init__(self, fd, temp=None):
        self.fd = fd
        self.temp = temp
        self.extra = b"" if temp is None else blob(temp)

    def close(self, abandon=False):
        try:
            os.close(self.fd)
        finally:
            if abandon and self.temp is not None:
                os.unlink(self.temp)

    def run(self, name, args):
        fd = self.fd
        if name == "read":
            return blob(os.read(fd, min(args.word(), 1 << 20)))
        if name == "write":
            return word(os.write(fd, args.take(args.word())))
        if name == "fstat":
            return _metadata(os.fstat(fd))
        if name == "position":
            return word(os.lseek(fd, 0, os.SEEK_CUR))
        if name == "seek":
            os.lseek(fd, args.word(), os.SEEK_SET)
        elif name == "truncate":
            os.ftruncate(fd, args.word())
        elif name == "syncData":
            getattr(os, "fdatasync", os.fsync)(fd)
        elif name == "syncAll":
            os.fsync(fd)
        else:
            raise ValueError(f"unknown file operation {name}")
        return b""


class Directory:
    extra = b""

    def __init__(self, entries):
        self.entries = entries

    def close(self, abandon=False):
        self.entries.close()

    def run(self, name, args):
        entry = next(self.entries, None)
        return word(0) if entry is None else word(1) + blob(entry.name)
