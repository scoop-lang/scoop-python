# Python 驱动 Scoop 任务树

最小需求是让 Python 安排 Scoop 任务何时运行。`CoroutineExecutor` 负责投递，`coroutineScope` 建立根 Job，Scoop 自己管理子任务、异常和取消。只要根任务使用 `yieldCoroutine`、`launch`、`async`、`blocking` 或传入的挂起回调，就可以独立于 `scoop.asyncio.EventLoop` 运行。等待 Python 回调里的 `asyncio.sleep`、数据库请求或网络请求也属于这种情况。

用到 Scoop 自己的 `currentEventLoop()` 及其服务时才需要[接入 I/O](IO.md)。如果 Scoop 拥有主循环，见[反向驱动](SCOOP-HOST.md)。三种场景共享同一套值转换、回调调用和取消协议。

## 最小执行模型

```mermaid
sequenceDiagram
    participant A as Python 调用者
    participant P as asyncio
    participant S as Scoop 执行器和 Job
    A->>P: await score(name, lookup)
    P->>S: 提交根调用并返回
    S-->>P: 通知有待执行的工作
    P->>S: 运行一批工作
    S-->>P: 请求 lookup(name)，挂起
    P->>P: 创建并等待 Python Task
    P->>S: 提交回调结果
    S-->>P: 通知有可恢复的工作
    P->>S: 执行恢复，等待子树结束
    S-->>P: 交付本次调用的最终结果
    P-->>A: 42
```

`async def score` 在首次执行时取 `asyncio.get_running_loop()`。按模块和循环取得会话，先创建完成用的 Future，保存本次的 `contextvars.copy_context()` 和回调强引用，再调用 `sp_start_score`。提交失败立即撤销这些引用。每次顶层调用独立建立根，取消一个调用不会取消同一会话里的其他树。导入包和创建协程对象都不启动后台线程。

Scoop 的启动顺序如下。这里用伪代码省略了参数解码和结果封送。

```text
startDispatchedCoroutine(pythonExecutor, {
    coroutineScope {
        request.install(job)
        ensureActive()
        score(name, lookupAdapter)
    }
}, completion)
```

`startDispatchedCoroutine` 自身不创建 Job。`request.install` 原子发布 Job，并处理在首次投递前已经到达的取消。`completion` 收到的是结构化作用域的最终结果。它只入队，不向外抛异常。低层 execution 的 `complete()` 还可能在它之后发生。`startCoroutine` 单独使用无法保证外线程完成后回到 Python 所在线程，缺少 executor 时 `yieldCoroutine` 也不会真正让出。

## 谁持有什么

| 对象 | 保存位置 | 最早释放时机 |
| --- | --- | --- |
| 会话、根 Job、工作项和 continuation | Scoop 受管表，按模块内编号查找 | 工作真实退出、待处理的回复全部收回 |
| Future、Python 回调、Context、尚未处理的原始异常 | Python 调用记录 | 根终态交付且所有回调已结束 |
| 子调用的 Python Task | 每次调用单独保存的强引用 | done callback 已取出结果并通知对端 |
| 唤醒用的 ctypes 函数指针 | 模块持有强引用，按会话编号路由 | 最后一次外部进入已返回，模块存续期内保留入口 |

外部编号在仍可能收到旧事件时不复用。C ABI 只传值、编号和受明确寿命约束的字节。Python 和 Scoop 分别保活自己的对象。工作表、回调表和取消处理都在离开锁后才调用另一端或执行用户代码。

## PythonExecutor

`PythonExecutor` 在 Scoop 侧实现 `CoroutineExecutor`，将运行机会交给现有 Python 循环。桥的 C 入口是随包生成的普通函数。下表中的名字表示拟定的内部职责。

| 入口或操作 | 行为 |
| --- | --- |
| `registerTask(parent)` | 在同一把锁下决定接纳并登记活动任务。开放时接纳，收尾中只接纳从仍活动的本执行器登记派生的子任务，停止后拒绝。 |
| `dispatch`、`dispatchResume` | 将 `CoroutineWork` 放入受管队列并请求唤醒。两者都排队，不在投递栈内运行。 |
| `dispatchBlocking` | 交给独立阻塞队列。按需使用专用 Python 线程池，工作线程经 `sp_run_blocking` 进入 Scoop，执行一次 `BlockingWork.run()`。 |
| `sp_take_batch`、`sp_run` | 循环线程领取当时就绪的编号和事件，逐个执行。被领取的工作在实际运行结束之前仍有强引用。 |
| `complete()` | 在最终通知及驱动退出后撤销一次登记。已接受的工作不可丢弃，关闭和投递在同一同步边界裁决。 |
| `sp_cancel`、`sp_reply_<signature>` | 按编号请求 Job 取消或提交已复制的回调结果。唤醒目标遵循其原有 execution。 |

队列可以使用 `scoop.platform.concurrent.Mutex` 保护。入队方在锁内发布工作并把“已通知”从否置为是，仅第一次在锁外经普通 `FunPtr` 调用 Python 唤醒函数。该调用可能等待 GIL，不能标记为 GC leaf。Python 唤醒函数只调用 [`loop.call_soon_threadsafe`](https://docs.python.org/3/library/asyncio-eventloop.html#asyncio.loop.call_soon_threadsafe) 安排领取，任何异常都在回调内处理。Python 调用 Scoop 使用 [`ctypes.CDLL`](https://docs.python.org/3/library/ctypes.html#ctypes.CDLL)。执行 Scoop 时释放 GIL，普通 Python 用户回调统一在所属循环上运行。

领取方在同一锁下交换出当前批次并清除已通知标志。新工作进入下一批，哪怕新工作来自刚恢复的任务。一次没有工作就不再安排回调。阻塞任务和其他线程同时投递也不会丢失唤醒。专用线程池的提交与存续覆盖全部已接纳的工作，关闭不能取消排队的 `BlockingWork`。即使 Job 已取消，也要让 Scoop 自己裁决是否运行实际闭包。无法调度已接纳工作属于严重的会话故障，禁止静默丢单或在循环线程内改做阻塞调用。

## Scoop 等待 Python

1. `lookupAdapter` 捕获本次根调用里 `lookup` 的编号。每调用一次都分配独立的调用编号，所以两个 `async` 子任务可以并发使用同一个 Python 函数。先登记等待槽，再安装取消处理和发布调用。若取消已获胜则跳过创建或立即发送取消，不能留下无人确认的请求。
2. 对复制传值的回调使用 `suspendCancellableCoroutine`。发布 `CALL` 后挂起。Python 领取事件时，从根调用的 Context 副本创建一个包装协程，在其中调用用户函数并 `await` 返回对象。创建 Task 前登记调用记录，兼容立即执行的任务工厂。同步抛出、返回不可等待对象和等待另一个循环的 Future 都按失败处理。
3. 即使 Task 在进入正文前被取消，done callback 也提取唯一结果，向 Scoop 传回成功、异常或取消，再释放子调用。通过 `tryResume` 或 `tryResumeWithException` 选择一次恢复。迟到结果仅用于确认收尾和释放资源。回调参数可以反复使用，禁止反复完成同一次等待。
4. 反向取消将 `CANCEL_CALL` 发给循环线程，由该线程对 Python Task 请求 `cancel()`。遇到先于创建到达的取消，保存标记并确认跳过的调用。若等待已经取消，适配器在 `finally` 中用 `nonCancellableScope` 等到 Python 子调用终止确认，确保其 `finally` 在上层退出前完成。双方都不能先等待根完成再发子调用确认。
5. `lookup` 内部的 `await scores.twice(...)` 复用会话，创建独立根。父调用经 Python Task 的正常等待关系取消嵌套调用。整个往返没有同步等待循环、嵌套运行循环或在 C 回调栈上执行用户协程。

Python 异常留在 Python 表中，桥传递该根内的错误编号、类型名和消息，Scoop 可捕获 `PythonError`。同一错误未处理地回到原调用时恢复原异常及 traceback。Scoop 新抛的业务异常转换为 `ScoopError`，有原始 Python 异常时保留异常链。`asyncio.CancelledError` 和 `CancellationException` 用独立的取消通道映射。所有原生回调在最外层捕获 `BaseException`，包括转换失败，禁止让 ctypes 丢弃异常。

## 取消和关闭

- Python 通过 [`asyncio.shield`](https://docs.python.org/3/library/asyncio-task.html#shielding-from-cancellation) 等待内部完成 Future。外层取消时只发一次 `sp_cancel`，保留终态等待者并继续接收事件。重复取消仍要等实际收尾。发出取消前结果若已在 Scoop 提交，保留该终态，外层已被取消的 Python Task 仍按 Python 的取消语义退出。实际清理失败保留并报告，不当作普通取消吞掉。
- Scoop 主动取消只影响所属根或相应的子调用。根必须等所有子任务、阻塞操作和回调结束。只有循环线程可以给尚未完成的 Future 设置终态。已完成或失效的调用只回收载荷。
- `async with scores.session()` 额外持有一次会话使用权。最后一位使用者退出后停止接纳新根，继续驱动已接纳任务、回调确认和关闭通知。活动登记、阻塞工作、在途唤醒及未交付事件均清空后才撤销会话。永远不替调用者关闭 Python 循环。
- 调用者提前强制关闭 loop 会破坏有序退出。唤醒遇到已关闭 loop 时标记故障并报告，禁止继续向已释放的 Python 对象回调。不能证明退出的原生资源保留到进程结束。正常路径必须在运行中的循环内等待关闭，禁止在解释器终止阶段尝试重新启动循环。

依据为 Scoop `docs/specs/SCOOP-SPEC.md` §11.9.1 至 §11.9.3、`SCOOP-RUNTIME-SPEC.md` §8 至 §9 及 Python 的 [Task](https://docs.python.org/3/library/asyncio-task.html) 和 [Future](https://docs.python.org/3/library/asyncio-future.html) 合同。
