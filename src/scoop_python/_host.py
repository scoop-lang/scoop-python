"""Advance a Python selector loop one ready batch at a time from Scoop."""

import asyncio
import ctypes as ct
import heapq
import math
import selectors

from ._bridge import ScoopError

_STEP = ct.CFUNCTYPE(ct.c_int64)


class _GuestLoop(asyncio.SelectorEventLoop):
    def __init__(self, selector):
        self.again = False
        self.timers = []
        super().__init__(selector)

    def call_soon(self, callback, *args, context=None):
        handle = super().call_soon(callback, *args, context=context)
        self.again = True
        return handle

    def call_at(self, when, callback, *args, context=None):
        handle = super().call_at(when, callback, *args, context=context)
        heapq.heappush(self.timers, handle)
        return handle

    def advance(self, root):
        self.again = False
        # Only retire timers already due before this batch. A deadline crossed
        # while a callback was running still needs another Python turn.
        before = self.time()
        while self.timers and (self.timers[0].cancelled() or self.timers[0].when() <= before):
            heapq.heappop(self.timers)
        self.stop()
        self.run_forever()
        if root.done():
            return -1
        if self.again:
            return 0
        while self.timers and self.timers[0].cancelled():
            heapq.heappop(self.timers)
        if self.timers:
            delay = max(0.0, self.timers[0].when() - self.time())
            return math.ceil(min(delay, 86400.0) * 1_000_000_000)
        # call_soon_threadsafe and executor completions wake the selector's
        # own self-pipe. Scoop only waits for its readiness.
        return -2


async def _main(main):
    try:
        return await main()
    finally:
        loop = asyncio.get_running_loop()
        current = asyncio.current_task()
        children = [task for task in asyncio.all_tasks(loop) if task is not current]
        for task in children:
            task.cancel()
        if children:
            await asyncio.gather(*children, return_exceptions=True)
        await loop.shutdown_asyncgens()
        await loop.shutdown_default_executor()


def run(module, main):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("run_with_scoop requires a thread without a running event loop")
    if not callable(main):
        raise TypeError("pass an async function to run_with_scoop")
    host = module.bind("scoopy_host", "c_int32", ("c_int32", _STEP))
    selector = selectors.DefaultSelector()
    loop = _GuestLoop(selector)
    try:
        root = loop.create_task(_main(main))
        failure = None

        @_STEP
        def step():
            nonlocal failure
            try:
                return loop.advance(root)
            except BaseException as exc:
                failure = exc
                return -1

        status = host(selector.fileno(), step)
        if failure is not None:
            raise failure
        if status or not root.done():
            raise ScoopError("Scoop could not drive the asyncio selector")
        return root.result()
    finally:
        loop.close()
        loop.timers.clear()
