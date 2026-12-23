"""Nonblocking POSIX I/O belonging to the calling asyncio loop."""

import asyncio
import errno
import os
import select
import socket
import sys
import time
from contextlib import closing

from ._wire import blob, word


def deadline(args, start_ns):
    return start_ns + args.word() * 1_000_000_000 + args.word()


def call_at(loop, when_ns, ready):
    # Keep the absolute deadline separate from the host loop's clock.
    # A coarse clock can round a short delay to an immediate callback.
    def fire():
        nonlocal handle
        remaining_ns = when_ns - time.monotonic_ns()
        if remaining_ns > 0:
            handle = loop.call_at(loop.time() + max(0.001, remaining_ns / 1e9), fire)
        else:
            ready()

    delay = max(0, when_ns - time.monotonic_ns()) / 1e9
    handle = loop.call_at(loop.time() + delay, fire)
    return lambda: handle.cancel()


async def _ready(*fds, write=False, until_ns=None):
    loop = asyncio.get_running_loop()
    wake = loop.create_future()

    def select_fd(fd):
        if not wake.done():
            wake.set_result(fd)

    add = loop.add_writer if write else loop.add_reader
    remove = loop.remove_writer if write else loop.remove_reader
    registered = []
    stop = None
    try:
        for fd in fds:
            add(fd, select_fd, fd)
            registered.append(fd)
        if until_ns is not None:
            stop = call_at(loop, until_ns, lambda: select_fd(None))
        return await wake
    finally:
        if stop is not None:
            stop()
        for fd in registered:
            remove(fd)


async def _attempt(fd, action, *, write=False):
    while True:
        try:
            return action()
        except BlockingIOError:
            await _ready(fd, write=write)


def _address(args):
    packed = args.take(args.word())
    scope, port = args.word(), args.word()
    if len(packed) == 4:
        return socket.AF_INET, (socket.inet_ntop(socket.AF_INET, packed), port)
    return socket.AF_INET6, (socket.inet_ntop(socket.AF_INET6, packed), port, 0, scope)


def _endpoint(address):
    host, port, *rest = address
    family = socket.AF_INET6 if rest else socket.AF_INET
    return (
        blob(socket.inet_pton(family, host.split("%")[0]))
        + word(rest[1] if rest else 0)
        + word(port)
    )


async def resolve(loop, args):
    host = args.take(args.word())
    port = args.word()
    family = {0: socket.AF_UNSPEC, 4: socket.AF_INET, 6: socket.AF_INET6}[args.word()]
    if b"\0" in host:
        raise ValueError("embedded NUL in host")
    try:
        results = await loop.getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise
    except OSError as exc:
        # CPython reports EAI_SYSTEM as the underlying OS error.
        raise socket.gaierror(socket.EAI_SYSTEM, str(exc)) from exc
    return word(len(results)) + b"".join(_endpoint(row[4]) for row in results)


async def _connect(loop, sock, address):
    if sock.family != socket.AF_INET6 or not address[3]:
        await loop.sock_connect(sock, address)
        return

    # Some loops resolve address[:2] again and drop the IPv6 interface.
    try:
        sock.connect(address)
    except (BlockingIOError, InterruptedError):
        await _ready(sock.fileno(), write=True)
        error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if error:
            raise OSError(error, os.strerror(error)) from None


async def open_socket(loop, name, args):
    family, address = _address(args)
    sock = socket.socket(family, socket.SOCK_DGRAM if name == "udp" else socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        if hasattr(socket, "SO_NOSIGPIPE") and name != "udp":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_NOSIGPIPE, 1)
        if name == "connect":
            await _connect(loop, sock, address)
        else:
            if args.word():
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
            if name == "listen":
                sock.listen(args.word())
        return Socket(sock, name == "connect")
    except BaseException:
        sock.close()
        raise


class Socket:
    def __init__(self, sock, connected):
        self.sock = sock
        self.extra = _endpoint(sock.getsockname())
        if connected:
            self.extra += _endpoint(sock.getpeername())
        self.read_error = None

    def close(self, abandon=False):
        self.sock.close()

    async def run(self, name, args):
        sock = self.sock
        fd = sock.fileno()
        if name == "accept":
            client, _ = await asyncio.get_running_loop().sock_accept(sock)
            try:
                client.setblocking(False)
                return Socket(client, True)
            except BaseException:
                client.close()
                raise
        if name == "shutdown":
            sock.shutdown(socket.SHUT_WR)
            return b""
        if name == "recv":
            if self.read_error is not None:
                raise OSError(*self.read_error)
            n = min(args.word(), 1 << 20)
            try:
                return blob(await _attempt(fd, lambda: sock.recv(n)))
            except OSError as error:
                self.read_error = error.args
                raise
        if name == "recvmsg":
            n = min(args.word(), 65535)
            data, _, flags, sender = await _attempt(fd, lambda: sock.recvmsg(n))
            return blob(data) + _endpoint(sender) + word(bool(flags & socket.MSG_TRUNC))
        if name == "sendto":
            _, address = _address(args)
            data = args.take(args.word())
            return word(await _attempt(fd, lambda: sock.sendto(data, address), write=True))
        if name == "send":
            data = args.take(args.word())
            flags = getattr(socket, "MSG_NOSIGNAL", 0)
            return word(await _attempt(fd, lambda: sock.send(data, flags), write=True))
        raise ValueError(f"unknown socket operation {name}")


async def _child_exit(pid):
    # Only wait for readiness. The Scoop platform owner reaps and caches the status.
    try:
        if sys.platform == "darwin":
            with closing(select.kqueue()) as queue:
                event = select.kevent(
                    pid,
                    filter=select.KQ_FILTER_PROC,
                    flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                    fflags=select.KQ_NOTE_EXIT,
                )
                queue.control([event], 0, 0)
                await _ready(queue.fileno())
        else:
            fd = os.pidfd_open(pid)
            try:
                await _ready(fd)
            finally:
                os.close(fd)
    except ProcessLookupError:
        # The child exited between try_wait and installing the watch.
        pass
    return b""


async def terminal(name, args, submitted_ns):
    fd = args.word()
    if name == "child":
        return await _child_exit(fd)
    if name == "fdWrite":
        data = args.take(args.word())
        return word(await _attempt(fd, lambda: os.write(fd, data), write=True))
    if name == "pty":
        n = min(args.word(), 1 << 20)
        try:
            return blob(await _attempt(fd, lambda: os.read(fd, n)))
        except OSError as error:
            if error.errno != errno.EIO or sys.platform != "linux":
                raise
            return blob(b"")
    resize = args.word()
    until_ns = deadline(args, submitted_ns) if args.word() else None
    ended = args.word()
    n = min(args.word(), 1 << 20)
    if ended:
        return blob(b"") + word(0)
    resize_ready = select.poll()
    resize_ready.register(resize, select.POLLIN)
    while True:
        # A zero timeout still consumes an already-ready resize or input event.
        if resize_ready.poll(0):
            return blob(b"") + word(2)
        try:
            return blob(os.read(fd, n)) + word(0)
        except BlockingIOError:
            if until_ns is not None and time.monotonic_ns() >= until_ns:
                return blob(b"") + word(1)
            chosen = await _ready(resize, fd, until_ns=until_ns)
            if chosen is None:
                return blob(b"") + word(1)
            if chosen == resize:
                return blob(b"") + word(2)
