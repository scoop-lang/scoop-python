"""Drive one Python socket operation using a host wait on the selector fd."""

import asyncio
import selectors
import socket
import threading
import time

import selector_probe


def test_selector():
    selector = selectors.DefaultSelector()
    loop = asyncio.SelectorEventLoop(selector)

    def step():
        loop.call_soon(loop.stop)
        loop.run_forever()

    try:
        fd = selector.fileno()
        step()
        # A timer cancels a pending watch, leaving the borrowed fd usable.
        assert selector_probe.wait_ready(fd, 5) == 0
        left, right = socket.socketpair()
        with left, right:
            left.setblocking(False)
            task = loop.create_task(loop.sock_recv(left, 1))
            step()
            assert not task.done()
            writer = threading.Timer(0.04, right.sendall, args=(b"x",))
            writer.start()
            assert selector_probe.wait_ready(fd, 2000) == 1
            step()
            step()
            writer.join()
            assert task.result() == b"x"
            # A readiness hint can be stale, in particular on macOS.
            seen = []
            notifier = threading.Timer(0.04, loop.call_soon_threadsafe, args=(seen.append, 42))
            notifier.start()
            until = time.monotonic() + 3
            while not seen and time.monotonic() < until:
                assert selector_probe.wait_ready(fd, 2000) == 1
                step()
            notifier.join()
            assert seen == [42]
        print(type(selector).__name__, "timeout / sock_recv / call_soon_threadsafe passed")
    finally:
        loop.close()


def test_connect():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(2)
        server.listen(1)
        assert selector_probe.connect_local(server.getsockname()[1])
        peer, _ = server.accept()
        with peer:
            peer.settimeout(2)
            assert peer.recv(1) == b""
        print("connectTcp localhost + close passed")


if __name__ == "__main__":
    test_selector()
    test_connect()
