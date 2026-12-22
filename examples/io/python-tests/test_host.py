"""The Scoop host owns the blocking wait. Python runs one ready batch per turn."""

import asyncio
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

import scoop_io as native


class ScoopHostTest(unittest.TestCase):
    def test_guest_timers_and_nested_calls(self):
        owner = threading.get_ident()

        async def main():
            async def lookup(value):
                self.assertEqual(threading.get_ident(), owner)
                await asyncio.sleep(0.01)
                return value + 1

            async def nested(value):
                return await native.delayed(value, 1, lookup)

            # Nested native work must share the host, without attaching another loop.
            def reject(*args):
                self.fail("unexpected native reader")

            asyncio.get_running_loop().add_reader = reject
            result, _ = await asyncio.gather(native.delayed(41, 1, nested), asyncio.sleep(0))
            return result

        self.assertEqual(native.run_with_scoop(main), 42)

    def test_selector_and_cross_thread_wakeup(self):
        async def main():
            loop = asyncio.get_running_loop()
            read, write = socket.socketpair()
            with read, write:
                read.setblocking(False)
                sender = threading.Timer(0.02, write.sendall, args=[b"reply"])
                sender.start()
                try:
                    data = await asyncio.wait_for(loop.sock_recv(read, 5), 2)
                finally:
                    sender.join()
            self.assertEqual(data, b"reply")
            self.assertNotEqual(await asyncio.to_thread(threading.get_ident), threading.get_ident())
            ready = loop.create_future()
            notify = threading.Timer(0.02, loop.call_soon_threadsafe, args=[ready.set_result, 42])
            notify.start()
            try:
                return await asyncio.wait_for(ready, 2)
            finally:
                notify.join()

        self.assertEqual(native.run_with_scoop(main), 42)

    def test_concurrent_scoop_hosts(self):
        def run_one(n):
            async def main():
                async def lookup(value):
                    await asyncio.sleep(0.001)
                    return value + 2

                return await native.delayed(n, 2, lookup)

            return native.run_with_scoop(main)

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(run_one, range(9))), list(range(2, 11)))

    def test_guest_close_and_exceptions(self):
        cleaned = []
        error = LookupError("main failed")

        async def child():
            try:
                await native.delayed(1, 60000, asyncio.sleep)
            finally:
                cleaned.append(True)

        async def main():
            asyncio.create_task(child())
            await asyncio.sleep(0.01)
            raise error

        with self.assertRaises(LookupError) as caught:
            native.run_with_scoop(main)
        self.assertIs(caught.exception, error)
        self.assertEqual(cleaned, [True])
        self.assertEqual(native.run_with_scoop(lambda: asyncio.sleep(0, result=42)), 42)

    def test_overdue_timer_added_by_the_current_batch(self):
        async def main():
            loop = asyncio.get_running_loop()
            result = loop.create_future()

            def finish(who):
                if not result.done():
                    result.set_result(who)

            loop.call_at(loop.time() - 10, finish, "due")
            fallback = loop.call_later(0.2, finish, "late")
            try:
                return await result
            finally:
                fallback.cancel()

        self.assertEqual(native.run_with_scoop(main), "due")

    def test_no_recursive_loop(self):
        async def main():
            with self.assertRaisesRegex(RuntimeError, "running event loop"):
                native.run_with_scoop(main)

        asyncio.run(main())
