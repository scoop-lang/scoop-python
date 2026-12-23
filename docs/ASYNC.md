# Python 驱动 Scoop 任务树

Python 调用生成的 `async def` 后，每次调用都有自己的 [Python 调用记录](../src/scoop_python/_bridge.py)、[Scoop 通道](../src/scoop_python/templates/channel.scoop)和根作用域。纯任务树只依赖 core 的协程能力。

## 调度

[PythonExecutor](../src/scoop_python/templates/executor.scoop) 用 `startDispatchedCoroutine` 启动根协程，在 `coroutineScope` 中执行业务函数。子任务沿用该执行器。每个工作项都由一个 `GcHandle<Ticket>` 保活。Python 收到通知后把工作排到所属循环，工作真正执行时使用 `scoopy_resume` 消费一次句柄。

| 事件 | 处理 |
| --- | --- |
| 普通工作 | `call_soon_threadsafe` 安排下一次执行，不在投递栈上递归驱动 |
| 阻塞工作 | 专用线程池运行 `BlockingWork.run()`，传递调用线程的 Python Context。取消后仍处理已接纳的工作 |
| 根取消入口 | 保存一次，取消时请求 Job 取消，正常完成时释放 |
| 同步回调 | Python 当场转换和回复，误传协程时报错并关闭该协程 |
| 挂起回调 | 在 Python 循环创建 Task，以请求句柄关联完成回调。允许并行多个请求和嵌套调用 |
| 子任务取消 | 通知对应的 Python Task。取消通知只借用原句柄，由完成回调统一回复 |
| Python I/O | [适配器](IO.md)安排计时器、非阻塞 socket、文件工作和终端描述符监听，Scoop 收到真实完成后解除借用 |
| 原生 I/O | 使用[通知描述符](IO.md#由-python-接收原生循环的通知)，注册和移除都在循环所属线程执行 |

## 等待和取消

Python 持有 ctypes 函数指针、回调、返回数据和异常对象。调用参数和结果按[类型映射](BINDINGS.md)复制，原生借用指针仅在回调返回前有效。等待 Python 挂起回调时使用 `suspendCancellableCoroutine` 和 `tryResume`。如果取消先到，迟来的回复仍释放句柄。

外层 Python Task 被取消时，调用记录转发取消到根和未完成的 Python 子任务。等待根终态及回调收尾时保护完成 Future，重复取消不会直接丢弃它。一个子任务在 Scoop 内先取消，只撤销对应的 Python 请求。调用返回前还会等待已发出的阻塞工作和未回复的 Task。

原生 `IllegalArgumentException` 对应 `ValueError`，取消对应 `asyncio.CancelledError`，其余原生错误对应 `ScoopError`。Python 回调异常若未经 Scoop 处理而回到 Python，重新抛出原对象。

仅在当前结构化任务树内使用回调。不要保存回调供调用结束后使用。让事件循环运行到调用收尾，强制关闭运行中的 Python 循环会阻止后续调度。

## 验证

`scoopy test examples/values` 覆盖并发、异步回调中再次调用 Scoop、跨线程阻塞工作、异常和双向取消。`scoopy test examples/io` 覆盖原生计时器、注册失败、关闭时撤销监听，以及连接 Python 提供的本地 TCP 服务。
