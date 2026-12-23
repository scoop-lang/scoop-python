"""One asyncio-backed Scoop EventLoop per exported suspend call."""

import errno
import socket
from contextvars import copy_context

from ._descriptors import Socket, call_at, deadline, open_socket, resolve, terminal
from ._files import PATH_OPS, path_op
from ._wire import Reader, encode, word


class Session:
    def __init__(self, loop, resume, error, workers):
        self.loop = loop
        self.resume = resume
        self.error = error
        self.workers = workers
        self.pending = {}
        self.timers = {}
        self.resources = {}
        self.next_id = 1

    def start(self, token, data, submitted_ns):
        try:
            args = Reader(data)
            name = args.read(("String",))
            if name == "timer":
                when_ns = deadline(args, submitted_ns)
                self.timers[token] = call_at(self.loop, when_ns, lambda: self._elapsed(token))
            elif name == "resolve":
                # getaddrinfo may already be on the default executor. Wait for it
                # to finish before retiring the Scoop request.
                self._task(token, resolve(self.loop, args), cancellable=False)
            elif name in {"connect", "listen", "udp"}:
                self._task(token, open_socket(self.loop, name, args))
            elif name in {"tty", "pty", "fdWrite", "child"}:
                self._task(token, terminal(name, args, submitted_ns))
            elif name in PATH_OPS:
                self._submit(token, path_op, name, args)
            elif name in {"close", "abandon"}:
                resource = self.resources.pop(args.word())
                if isinstance(resource, Socket):
                    resource.close()
                    self.resume(token)
                else:
                    self._submit(token, resource.close, name == "abandon")
            else:
                resource = self.resources[args.word()]
                if isinstance(resource, Socket):
                    self._task(token, resource.run(name, args))
                else:
                    self._submit(token, resource.run, name, args)
        except BaseException as exc:
            self._fail(token, exc)

    def _task(self, token, coroutine, *, cancellable=True):
        try:
            task = self.loop.create_task(coroutine)
        except BaseException:
            coroutine.close()
            raise
        self.pending[token] = (task, cancellable)
        task.add_done_callback(lambda done: self._finished(token, done))

    def _submit(self, token, function, *args):
        # Cancel the executor's own Future. Cancelling an asyncio wrapper would
        # discard the result of a running syscall and release the borrow early.
        context = copy_context()
        future = self.workers.submit(context.run, function, *args)
        self.pending[token] = (future, True)
        future.add_done_callback(
            lambda done: self.loop.call_soon_threadsafe(
                self._finished, token, done, context=context
            )
        )

    def cancel(self, token):
        stop = self.timers.pop(token, None)
        if stop is not None:
            stop()
            self.resume(token, -1)
        elif token in self.pending:
            work, cancellable = self.pending[token]
            if cancellable:
                work.cancel()

    def _elapsed(self, token):
        del self.timers[token]
        self.resume(token)

    def stop_timers(self):
        # Only unconsumed schedule() notifications can outlive the root.
        for token in tuple(self.timers):
            self.cancel(token)

    def _finished(self, token, work):
        del self.pending[token]
        if work.cancelled():
            self.resume(token, -1)
            return
        try:
            result = work.result()
            if result is None:
                result = b""
            elif not isinstance(result, bytes):
                handle = self.next_id
                self.next_id += 1
                self.resources[handle] = result
                result = word(handle) + result.extra
        except BaseException as exc:
            self._fail(token, exc)
        else:
            self.resume(token, 0, result)

    def _fail(self, token, exc):
        if isinstance(exc, socket.gaierror) and exc.errno is not None:
            system = exc.__cause__ if exc.errno == socket.EAI_SYSTEM else None
            code = system.errno if isinstance(system, OSError) else None
            self.resume(token, -5, word(exc.errno) + word(code or 0))
        elif isinstance(exc, OSError):
            self.resume(token, -4, word(exc.errno or errno.EIO))
        elif isinstance(exc, (ValueError, OverflowError)):
            self.resume(token, -3, encode(("String",), str(exc)))
        else:
            self.error(token, exc)
