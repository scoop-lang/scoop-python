"""Checks run against the installed wheel, without the build backend."""

import asyncio
import contextvars
import inspect
import math
import threading
import unittest
from collections import deque

import scoop_values as api


class ValuesTest(unittest.TestCase):
    def test_call_shapes(self):
        self.assertEqual(api.add(41), 42)
        self.assertEqual(api.add(b=23, a=19), 42)
        self.assertIsNone(api.nothing())
        self.assertEqual(api.sum(), 0)
        self.assertEqual(api.sum(-1, 0, 43), 42)
        self.assertEqual(api.octets(), b"")
        self.assertEqual(api.octets(-128, -1, 0, 127), b"\x80\xff\x00\x7f")
        with self.assertRaises(OverflowError):
            api.octets(128)
        self.assertEqual(api.pick_long(2**47), 2**47)
        self.assertEqual(api.pick_plus(1, 41), 42)
        with self.assertRaises(TypeError):
            api.pick_plus(1)
        with self.assertRaises(OverflowError):
            api.pick_int(2**47)
        with self.assertRaises(TypeError):
            api.add(True)
        with self.assertRaisesRegex(ValueError, "negative value"):
            api.checked(-1)

    def test_integer_widths(self):
        mins = tuple(-(1 << (bits - 1)) for bits in (8, 16, 32, 64))
        unsigned = tuple((1 << bits) - 1 for bits in (8, 16, 32, 64))
        self.assertEqual(api.signed(mins), mins)
        self.assertEqual(api.unsigned(unsigned), unsigned)
        with self.assertRaises(OverflowError):
            api.unsigned((0, 0, 0, -1))
        with self.assertRaises(OverflowError):
            api.signed((128, 0, 0, 0))

    def test_floats(self):
        a, b = api.decimals(-0.0, math.inf)
        self.assertEqual(math.copysign(1.0, a), -1.0)
        self.assertEqual(b, math.inf)
        a, b = api.decimals(math.nan, 0.125)
        self.assertTrue(math.isnan(a))
        self.assertEqual(b, 0.125)

    def test_text(self):
        value = (False, "𐍈", "中文\0e\u0301")
        self.assertEqual(api.greet(*value), value)
        self.assertIsNone(api.optional(None))
        self.assertEqual(api.optional(""), "")
        self.assertEqual(api.optional(value[-1]), value[-1])
        with self.assertRaises(TypeError):
            api.greet(True, "xx", "")
        with self.assertRaises(UnicodeEncodeError):
            api.optional("\ud800")

    def test_bytes(self):
        for value in (b"", b"\x00\xff", bytes(range(256))):
            self.assertEqual(api.binary(memoryview(value)), value)
            original = bytearray(value)
            result = api.buffer(original)
            self.assertIsInstance(result, bytearray)
            self.assertIsNot(result, original)
            self.assertEqual(result, value)

    def test_deque_and_keyword(self):
        pending = deque(["first"])
        source, result = api.queue(from_=["中文", "last"], pending=pending)
        self.assertEqual(source, ["中文", "last"])
        self.assertEqual(result, deque(["first", "中文", "last"]))
        self.assertEqual(pending, deque(["first"]))

    def test_containers(self):
        nested = [[], [None, -42, 1], []]
        self.assertEqual(api.nested(nested), nested)
        labels = {"😄": [0, -1], "empty": []}
        self.assertEqual(api.labels(labels), labels)
        self.assertEqual(api.unique({"red", "blue"}), {"red", "blue"})
        with self.assertRaises(TypeError):
            api.labels({1: [42]})

    def test_sync_callback(self):
        self.assertEqual(api.transform("abc", str.upper), "ABC")
        error = LookupError("unknown")

        def fail(_):
            raise error

        with self.assertRaises(LookupError) as raised:
            api.transform("", fail)
        self.assertIs(raised.exception, error)


class AsyncTest(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_and_nested(self):
        self.assertTrue(inspect.iscoroutinefunction(api.score))
        names = []

        async def lookup(name):
            names.append(name)
            return await api.twice(20)

        self.assertEqual(await api.score("小\0明", lookup), 42)
        self.assertEqual(names, ["小\0明"])
        running = set()
        ready = asyncio.Event()

        async def rendezvous(number):
            running.add(number)
            if len(running) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 5)
            return number

        self.assertEqual(await api.parallel(rendezvous), 42)
        values = await asyncio.gather(*(api.twice(i) for i in range(32)))
        self.assertEqual(values, list(range(0, 64, 2)))

    async def test_blocking_callback_context(self):
        caller = threading.get_ident()
        delta = contextvars.ContextVar("delta")
        delta.set(2)

        def step(value):
            self.assertNotEqual(threading.get_ident(), caller)
            return value + delta.get()

        self.assertEqual(await asyncio.wait_for(api.offload(40, step), 5), 42)
        self.assertEqual(threading.get_ident(), caller)

    async def test_failures(self):
        failure = LookupError("async lookup")

        async def fail(_):
            raise failure

        with self.assertRaises(LookupError) as raised:
            await api.score("fail", fail)
        self.assertIs(raised.exception, failure)
        with self.assertRaises(TypeError):
            await api.score("sync", len)
        with self.assertRaises(OverflowError):
            await api.score("", lambda _: asyncio.sleep(0, result=1 << 40))

        async def cancelled(_):
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await api.score("cancel", cancelled)

    async def test_cancel_outer_and_wait_for_python_cleanup(self):
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def wait(_):
            started.set()
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        task = asyncio.create_task(api.score("cancel", wait))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cleaned.is_set())
        self.assertEqual(await api.twice(21), 42)

    async def test_cancel_scoop_child_independently(self):
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def lookup(stage):
            if stage == "child":
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cleaned.set()
            elif stage == "ready":
                await asyncio.wait_for(started.wait(), 5)
                return 0
            else:
                await asyncio.wait_for(cleaned.wait(), 5)
                return 42

        self.assertEqual(await api.cancelOne(lookup), 42)
