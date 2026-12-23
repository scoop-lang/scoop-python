"""Run a generated bridge using the calling Python loop and per-call native tickets."""

import asyncio
import ctypes as ct
import inspect
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from ._loader import Module
from ._wire import Reader, decode, encode, word

_OUTPUT = ct.CFUNCTYPE(None, ct.c_int32, ct.c_void_p, ct.c_int64)
_REQUEST = ct.CFUNCTYPE(None, ct.c_int32, ct.c_int32, ct.c_uint64, ct.c_void_p, ct.c_int64)
_WORK, _BLOCKING, _ROOT, _CALL, _AWAIT, _CANCEL, _WATCH, _REMOVE, _IO, _STOP_IO = range(10)
_MISSING = object()
# A registered Scoop task can submit blocking work during asyncio shutdown.
_WORKERS = ThreadPoolExecutor(thread_name_prefix="scoopy")


class ScoopError(RuntimeError):
    """An exception from the bound Scoop function."""


class Bridge:
    def __init__(self, library, runtime):
        self.module = Module(library, runtime)
        self.start = self.module.bind(
            "scoopy_start", "None", ("c_int32", "c_void_p", "c_int64", _OUTPUT, _REQUEST)
        )
        self.resume = self.module.bind(
            "scoopy_resume", "None", ("c_uint64", "c_int32", "c_void_p", "c_int64")
        )

    def invoke(self, index, params, result, values):
        return _Call(self, index, params, result, values).sync()

    async def invoke_async(self, index, params, result, values):
        call = _Call(self, index, params, result, values)
        return await call.run()


class _Call:
    def __init__(self, bridge, index, params, result, values):
        self.bridge = bridge
        self.index = index
        self.result = result
        self.callbacks = {}
        self.errors = {}
        self.pending = {}
        self.io = None
        self.workers = set()
        self.root = None
        self.descriptor = None
        self.drive = None
        self.cancelled = False
        self.loop = None
        self.outcome = None
        parts = []
        count = 0
        for i, (spec, value) in enumerate(zip(params, values, strict=True)):
            if value is _MISSING:
                continue
            if count != i:
                raise TypeError("only trailing Scoop defaults may be omitted")
            count += 1
            if spec[0] in ("Function", "Suspend"):
                if not callable(value):
                    raise TypeError("expected a callable")
                self.callbacks[i] = (spec, value)
            else:
                parts.append(encode(spec, value))
        self.data = word(count) + b"".join(parts)
        self.output = _OUTPUT(self._output)
        self.request = _REQUEST(self._request)

    def _start(self):
        self.bridge.start(self.index, self.data, len(self.data), self.output, self.request)

    def _resume(self, token, status=0, data=b""):
        self.bridge.resume(token, status, data, len(data))

    def _output(self, status, pointer, size):
        data = ct.string_at(pointer, size)
        if self.loop is None:
            self.outcome = (status, data)
        else:
            self.loop.call_soon_threadsafe(self.done.set_result, (status, data))

    def _result(self):
        if self.outcome is None:
            raise ScoopError("Scoop returned without a result")
        status, data = self.outcome
        if status == 0:
            return decode(self.result, data)
        if status == -1:
            raise asyncio.CancelledError()
        if status > 0:
            raise self.errors[status]
        error = ValueError if status == -3 else ScoopError
        raise error(decode(("String",), data))

    def _error(self, token, error):
        if isinstance(error, asyncio.CancelledError):
            self._resume(token, -1)
        else:
            code = len(self.errors) + 1
            self.errors[code] = error
            self._resume(token, code)

    def _callback(self, index, data):
        spec, function = self.callbacks[index]
        reader = Reader(data)
        args = [reader.read(arg) for arg in spec[1:-1]]
        reader.finish()
        return spec[-1], function(*args)

    def _request(self, kind, index, token, pointer, size):
        # Copy while the managed buffer is borrowed. Synchronous callbacks must
        # respond before the C function returns. Other work belongs to asyncio.
        data = ct.string_at(pointer, size)
        if kind == _WATCH:
            # attach() and ready() run on the owning asyncio thread. Keep a
            # single reader and replace only the one-shot Scoop resume ticket.
            if self.descriptor is None:
                try:
                    self.loop.add_reader(index, self._ready)
                except BaseException as exc:
                    self._error(token, exc)
                    return
                self.descriptor = index
            self.drive = token
        elif kind == _REMOVE:
            self.loop.remove_reader(self.descriptor)
            self.descriptor = None
            # The onRemoved acknowledgement must follow the current drive.
            self.loop.call_soon(self._resume, token)
        elif kind == _CALL:
            try:
                spec, value = self._callback(index, data)
                if inspect.iscoroutine(value):
                    value.close()
                    raise TypeError("synchronous callback returned a coroutine")
                payload = encode(spec, value)
            except BaseException as exc:
                self._error(token, exc)
            else:
                self._resume(token, 0, payload)
        elif kind == _IO:
            submitted_ns = time.monotonic_ns()
            self.loop.call_soon_threadsafe(self._start_io, token, data, submitted_ns)
        else:
            self.loop.call_soon_threadsafe(self._dispatch, kind, index, token, data)

    def _start_io(self, token, data, submitted_ns):
        if self.io is None:
            from ._asyncio import Session

            self.io = Session(self.loop, self._resume, self._error, _WORKERS)
        self.io.start(token, data, submitted_ns)

    def _ready(self):
        if self.drive is not None:
            ticket, self.drive = self.drive, None
            self._resume(ticket)

    def _dispatch(self, kind, index, token, data):
        if kind == _WORK:
            self._resume(token)
        elif kind == _STOP_IO:
            if self.io is not None:
                self.io.cancel(token)
        elif kind == _BLOCKING:
            worker = self.loop.run_in_executor(_WORKERS, copy_context().run, self._resume, token)
            self.workers.add(worker)
            worker.add_done_callback(self.workers.discard)
        elif kind == _ROOT:
            self.root = token
            if self.cancelled:
                self._cancel()
        elif kind == _CANCEL:
            task = self.pending.get(token)
            if task is not None and not task.cancelling():
                task.cancel()
        elif kind == _AWAIT:
            if self.cancelled or self.done.done():
                self._resume(token, -1)
                return

            async def invoke():
                spec, awaitable = self._callback(index, data)
                return encode(spec, await awaitable)

            task = self.loop.create_task(invoke())
            self.pending[token] = task
            task.add_done_callback(lambda finished: self._answer(token, finished))

    def _answer(self, token, task):
        del self.pending[token]
        try:
            data = task.result()
        except BaseException as exc:
            self._error(token, exc)
        else:
            self._resume(token, 0, data)

    def _cancel(self):
        self.cancelled = True
        if self.root is not None:
            token, self.root = self.root, None
            self._resume(token, -1)
        for task in self.pending.values():
            if not task.cancelling():
                task.cancel()

    def _release(self):
        # The foreign function pointers hold bound methods. Break the cycle
        # only after native completion and after all callback replies.
        self.output = self.request = None
        self.io = None
        self.callbacks.clear()
        self.errors.clear()

    def sync(self):
        try:
            self._start()
            return self._result()
        finally:
            self._release()

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.done = self.loop.create_future()
        try:
            self._start()
            while not self.done.done():
                try:
                    await asyncio.shield(self.done)
                except asyncio.CancelledError:
                    self._cancel()
            self.outcome = self.done.result()
            if self.root is not None:
                self._resume(self.root)
                self.root = None
            if self.io is not None:
                self.io.stop_timers()
            # A Scoop child may have stopped waiting independently. Its ticket
            # still has to be consumed before releasing Python's callbacks.
            if self.pending or self.workers:
                for task in self.pending.values():
                    if not task.cancelling():
                        task.cancel()
                drain = asyncio.gather(
                    *self.pending.values(), *self.workers, return_exceptions=True
                )
                while not drain.done():
                    try:
                        await asyncio.shield(drain)
                    except asyncio.CancelledError:
                        self.cancelled = True
            if self.cancelled:
                raise asyncio.CancelledError()
            return self._result()
        finally:
            self._release()
