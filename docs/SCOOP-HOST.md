# Scoop 驱动 Python async

默认原生后端下，包含 `context(loop: EventLoop)` 挂起入口的 wheel 会生成 `run_with_scoop(main)`。传入一个无参数的异步函数，返回它的结果或重新抛出异常。若当前线程已有运行中的 Python 事件循环，应直接 `await` 生成的函数。

```python
import asyncio
import scoop_io

async def lookup(n):
    await asyncio.sleep(0.01)
    return n + 2

async def main():
    return await scoop_io.delayed(40, 1, lookup)

assert scoop_io.run_with_scoop(main) == 42
```

## 一轮执行

[Python 入口](../src/scoop_python/_host.py) 创建专用 `SelectorEventLoop`、系统选择器和根任务。通过 ctypes 调用[原生入口](../src/scoop_python/templates/host.scoop) `scoopy_host`，由 `eventLoop().run` 在当前线程等待系统事件。

1. Scoop 通过函数指针进入 Python。调用 `stop()` 后再 `run_forever()`，执行一批就绪回调。运行中的用户代码可以调用 `get_running_loop()`。桥只用公开的调度接口。
2. 本轮有新工作时，Python 返回零，Scoop 通过 `yieldCoroutine()` 让其他任务推进。已结束时返回 -1。
3. 没有就绪工作时，取最近一个未取消的 TimerHandle，用 `loop.time()` 换算相对纳秒数。每轮开始时只淘汰此前已到期和取消的记录。该轮刚加入的过期计时器需要下一轮执行。
4. 没有定时器时返回 -2，Scoop 用 [waitReadable](WAIT-READABLE.md) 等待选择器的聚合描述符。有截止时间时同时安排原生定时器，到时取消等待。等待结束并撤销监听后再进入 Python。

macOS 使用 kqueue，Linux 使用 epoll。套接字和跨线程唤醒管道均归 asyncio。Scoop 在 Dispatch 或 io_uring 上仅监听聚合描述符，允许通知已过时导致一次空步骤。

## 嵌套与收尾

Python 调入一个 C 导出时会获得新的 Scoop 执行上下文。为复用相同的原生循环，单步回调期间在所属线程保存宿主会话的 GC 句柄。借用时先消费再换入一个新句柄，单步返回时释放。线程局部存储中不放受管引用。不同线程可各自创建宿主。

同一模块的 `EventLoop` 调用在宿主作用域中启动子任务，无需再向 Python 注册原生监听。结果和取消使用[双向回调通道](ASYNC.md)。业务失败只交给对应任务。根结束时取消和等待其余 Python 任务，关闭异步生成器和默认执行器，然后退出 Scoop 作用域并关闭 Python 循环。

[测试](../examples/io/python-tests/test_host.py)覆盖计时器、跨线程唤醒、嵌套挂起回调、并发宿主、异常和清理。两种主循环都跑[本地 TCP](../examples/io/python-tests/test_io.py)。Python 进程先启动，当前支持标准库 selector 循环。独立 Scoop 可执行文件嵌入 CPython、第三方事件循环和跨模块共享宿主未包含在该接口中。
