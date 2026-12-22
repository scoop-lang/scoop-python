import asyncio
import unittest
from unittest.mock import patch

import scoop_io as native


class EventLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_timer_and_callback(self):
        active = []

        async def twice(number):
            await asyncio.sleep(0)
            active.append(number)
            return number * 2

        tasks = [native.delayed(number, 10, twice) for number in (1, 21)]
        self.assertEqual(await asyncio.gather(*tasks), [2, 42])
        self.assertCountEqual(active, [1, 21])

    async def test_timer_cancellation_removes_reader(self):
        loop = asyncio.get_running_loop()
        registered = asyncio.Event()
        readers = set()
        original_add = loop.add_reader
        original_remove = loop.remove_reader

        def watch(fd, *args):
            original_add(fd, *args)
            readers.add(fd)
            registered.set()

        def unwatch(fd):
            found = original_remove(fd)
            readers.remove(fd)
            return found

        with patch.object(loop, "add_reader", watch), patch.object(loop, "remove_reader", unwatch):
            task = asyncio.create_task(native.delayed(1, 60000, asyncio.sleep))
            await asyncio.wait_for(registered.wait(), 5)
            await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            self.assertFalse(readers)

    async def test_watch_registration_failure(self):
        loop = asyncio.get_running_loop()
        with (
            patch.object(loop, "add_reader", side_effect=NotImplementedError("unsupported loop")),
            self.assertRaisesRegex(NotImplementedError, "unsupported loop"),
        ):
            await native.delayed(0, 0, asyncio.sleep)

    async def test_loopback_connection(self):
        await check_loopback(self)


class NativeHostNetworkTest(unittest.TestCase):
    def test_host_loopback_connection(self):
        native.run_with_scoop(lambda: check_loopback(self))


async def check_loopback(case):
    closed = asyncio.Event()

    async def accept(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        case.assertTrue(await asyncio.wait_for(native.connectLocal(port), 5))
        await asyncio.wait_for(closed.wait(), 5)
