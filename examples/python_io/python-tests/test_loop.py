import asyncio
import errno
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

import python_io as lib


def localhost(loop, family, address):
    resolve = loop.getaddrinfo

    async def lookup(host, port, *args, **kwargs):
        # A loop may resolve numeric endpoints inside sock_connect.
        if host != b"localhost":
            return await resolve(host, port, *args, **kwargs)
        if kwargs["family"] != family:
            return []
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address)]

    return patch.object(loop, "getaddrinfo", side_effect=lookup)


class PythonLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_bound_loop_and_queued_notifications(self):
        loop = asyncio.get_running_loop()
        self.assertFalse(hasattr(lib, "run_with_scoop"))
        with (
            patch.object(loop, "add_reader", side_effect=AssertionError("native loop attached")),
            patch.object(loop, "call_at", wraps=loop.call_at) as schedule,
        ):
            self.assertTrue(await lib.implicit())
            self.assertTrue(await lib.timers())
            self.assertTrue(schedule.called)

    async def test_sleep_respects_the_requested_duration(self):
        async def finished(millis):
            self.assertGreaterEqual(time.monotonic_ns() - start, millis * 1_000_000)
            return millis

        for millis in (1, 5):
            start = time.monotonic_ns()
            self.assertEqual(await lib.delayed(millis, millis, finished), millis)

    async def test_notification_failure_cancels_root_and_is_reported(self):
        with self.assertRaisesRegex(lib.ScoopError, "notification failed"):
            await asyncio.wait_for(lib.failedTimer(), 3)
        self.assertTrue(await lib.implicit())

    async def test_concurrent_reentry_and_cancellation(self):
        owner = threading.get_ident()

        async def value(n):
            self.assertEqual(owner, threading.get_ident())
            return n + 2

        async def nested(n):
            return await lib.delayed(n, 1, value)

        results = await asyncio.gather(*(lib.delayed(i, 2, nested) for i in range(6)))
        self.assertEqual(results, list(range(2, 8)))
        with self.assertRaises(ValueError):
            await lib.delayed(0, -1, value)
        task = asyncio.create_task(lib.delayed(1, 60_000, value))
        await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await lib.delayed(40, 0, value), 42)

    async def test_socket_methods_belong_to_python(self):
        loop = asyncio.get_running_loop()
        closed = asyncio.Event()

        async def serve(reader, writer):
            try:
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                closed.set()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        async with server, asyncio.timeout(5):
            address = server.sockets[0].getsockname()
            with (
                localhost(loop, socket.AF_INET, address) as dns,
                patch.object(loop, "sock_connect", wraps=loop.sock_connect) as connect,
            ):
                port = address[1]
                self.assertTrue(await lib.connectLocal(port))
                dns.assert_any_await(
                    b"localhost", port, family=socket.AF_INET, type=socket.SOCK_STREAM
                )
                connect.assert_awaited_once()
                await closed.wait()

    async def test_scoped_ipv6_connect_keeps_interface(self):
        loop = asyncio.get_running_loop()
        scope = socket.if_nametoindex("lo0" if sys.platform == "darwin" else "lo")
        connect = socket.socket.connect
        attempts = []

        def record(sock, address):
            attempts.append(address)
            return connect(sock, address)

        async with asyncio.timeout(5):
            with socket.socket(socket.AF_INET6) as listener:
                listener.bind(("::1", 0))
                listener.listen()
                port = listener.getsockname()[1]
                address = ("::1", port, 0, scope)
                with (
                    localhost(loop, socket.AF_INET6, address),
                    patch.object(socket.socket, "connect", record),
                ):
                    self.assertTrue(await lib.connectLocal(port))
                    listener.close()
                    with self.assertRaises(lib.ScoopError):
                        await lib.connectLocal(port)
                self.assertEqual(attempts, [address, address])

    async def test_address_family_scope_and_error_domain(self):
        loop = asyncio.get_running_loop()
        with patch.object(
            loop,
            "getaddrinfo",
            return_value=[(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 42, 0, 19))],
        ) as dns:
            self.assertEqual(await lib.resolve("name", 42), 19)
            dns.assert_awaited_once_with(
                b"name", 42, family=socket.AF_INET6, type=socket.SOCK_STREAM
            )
        with patch.object(
            loop, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_NONAME, "not found")
        ):
            self.assertEqual(await lib.resolve("missing", 42), socket.EAI_NONAME)
        with patch.object(loop, "getaddrinfo", side_effect=OSError(errno.EIO, "resolver error")):
            self.assertEqual(await lib.resolve("failed", 42), errno.EIO)
        for host, port in (("not\0valid", 1), ("name", -1), ("name", 65536)):
            with self.assertRaises(ValueError):
                await lib.resolve(host, port)

    async def test_resolver_cancelled_independently_ends_tcp_race(self):
        loop = asyncio.get_running_loop()
        with (
            patch.object(loop, "getaddrinfo", side_effect=asyncio.CancelledError),
            self.assertRaises(asyncio.CancelledError),
        ):
            await asyncio.wait_for(lib.connectLocal(42), 3)
        self.assertTrue(await lib.implicit())

    async def test_stream_endpoints_half_close_and_short_transfers(self):
        loop = asyncio.get_running_loop()
        port = loop.create_future()

        async def ready(number):
            port.set_result(number)

        payload = bytes(range(256)) * 200
        send = socket.socket.send

        blocked = []

        def short_send(sock, data, *args):
            if sock.family == socket.AF_INET and sock.getsockname()[1] == port.result():
                if not blocked:
                    blocked.append(sock.fileno())
                    raise BlockingIOError()
                data = data[:2048]
            return send(sock, data, *args)

        async with asyncio.timeout(10):
            with (
                patch.object(loop, "sock_accept", wraps=loop.sock_accept) as accept,
                patch.object(socket.socket, "send", short_send),
                patch.object(loop, "add_writer", wraps=loop.add_writer) as watch,
                patch.object(loop, "remove_writer", wraps=loop.remove_writer) as unwatch,
            ):
                service = asyncio.create_task(lib.echo(ready))
                reader, writer = await asyncio.open_connection("127.0.0.1", await port)
                try:
                    local = writer.get_extra_info("sockname")
                    writer.write(payload)
                    await writer.drain()
                    writer.write_eof()
                    self.assertEqual(await reader.read(), payload)
                    self.assertEqual(await service, local[1])
                    accept.assert_awaited_once()
                    self.assertIn(blocked[0], [call.args[0] for call in watch.call_args_list])
                    unwatch.assert_any_call(blocked[0])
                finally:
                    writer.close()
                    await writer.wait_closed()

    async def test_read_cancellation_and_concurrent_close(self):
        async with asyncio.timeout(5):
            self.assertTrue(await lib.cancellation())

    async def test_cancel_root_closes_listener(self):
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        task = asyncio.create_task(lib.waitForPeer(ready.set_result))
        port = await ready
        await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))

    async def test_accept_completing_after_cancellation_closes_the_new_stream(self):
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        accepted = loop.create_future()
        accept = loop.sock_accept

        async def late_accept(listener):
            result = await accept(listener)
            accepted.set_result(result[0])
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                return result

        async with asyncio.timeout(5):
            with patch.object(loop, "sock_accept", side_effect=late_accept):
                task = asyncio.create_task(lib.waitForPeer(ready.set_result))
                reader, writer = await asyncio.open_connection("127.0.0.1", await ready)
                try:
                    incoming = await accepted
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertEqual(incoming.fileno(), -1)
                    self.assertEqual(await reader.read(), b"")
                finally:
                    writer.close()
                    await writer.wait_closed()

    async def test_empty_and_truncated_datagrams(self):
        async with asyncio.timeout(5):
            self.assertTrue(await lib.datagrams())
