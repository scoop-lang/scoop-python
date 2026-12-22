# 在原生循环中等待一个借用的 fd 可读

**提案**　在 macOS 和 Linux 的 `scoop.asyncio.host` 包增加一个 `PlatformEventLoop` 扩展。每次调用只等一次可读提示。调用成功、失败或因取消抛出时，本次原生监听一定已经解除。调用方可以在退出后立即关闭描述符。

这是[上游缺口 2](GAPS.md) 的设计，尚未实施。以下文件相对于 `scoop-base-cones/src/scoop.asyncio/`，基线为 `d5148ddabd96`。

## API 和适用范围

```scoop
@Unsafe
public suspend fun PlatformEventLoop.waitReadable(fd: Int): Unit
```

| 项目 | 约定 |
| --- | --- |
| 使用者 | 持有 `eventLoop()` 返回值的宿主。在它的 `run` 或 `attach` 作用域内调用，沿用 `state.requireJob()` 检查。保持 `EventLoop` 接口和相反方向的 `EventLoopHost.watch` 不变。 |
| 所有权 | 调用方持有一个有效、支持读就绪通知的 fd，保证借用期间不关闭、不替换、不复用其编号。裸整数无法表达该寿命，因此标记 `@Unsafe`。Scoop 不读取、不消费、不复制、不修改标志、不关闭它。 |
| 结果 | 允许已就绪时立即选中。正常返回只表示应重新查询，可能是数据、EOF、挂断、待检查的错误或已经过时的通知。调用方必须用非阻塞方式确认实际状态。没有持续订阅。 |
| 失败 | 负 fd 抛 `IllegalArgumentException`。循环错误、缺少活动 Job 与其他 I/O 一致。后端报告的注册和等待失败转成带原生错误域与错误码的 `PlatformException`。已关闭或被并发替换的正数 fd 违反借用前提，无法通过一次检查消除该竞态。 |
| 取消 | 所属 Job 请求取消。若取消先选中，等后端不再接触该 fd 后抛 `CancellationException`。完成先选中则保留该结果。任何路径都只恢复一次。 |

首个消费者是单线程 Python 宿主。它保存具体的 `PlatformEventLoop`，再给业务代码绑定静态类型为 `EventLoop` 的服务。仅有 `currentEventLoop()` 时需要确认实际类型和 owner 线程。多 worker 的 `AsyncRuntime` 不提供本提案的扩展，不为 Windows、iOS、HMOS 或外部 EventLoop 增加无法履行的接口。普通任务树仍不依赖 fd。

## 为什么一个 fd 足够作为首选方案

Python 继续管理原有 socket、管道、读写兴趣和线程间通知。桥保留传给 `SelectorEventLoop` 的 selector，通过 [KqueueSelector](https://docs.python.org/3/library/selectors.html#selectors.KqueueSelector) 或 [EpollSelector](https://docs.python.org/3/library/selectors.html#selectors.EpollSelector) 的 `fileno()` 借用聚合描述符。即使 Python 只关心某个 socket **可写**，也只需等聚合描述符**可读**。Scoop 被唤醒后，Python 自己以零超时取出具体事件。

[epoll(7)](https://man7.org/linux/man-pages/man7/epoll.7.html) 说明了 epoll fd 的可读条件，Apple 的 [XNU kqueue 实现](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_event.c) 也有嵌套读监听逻辑。[此前实验](PLAN.md) 只验证了外层 kqueue 和 epoll。以下两条原生路径都要实测才能确认可用于 Python。

## 在现有操作上实现

在 `Cone.toml` 给 macOS 和 Linux 共同选中一份扩展源文件，如 `platform/desktop_unix/wait_readable.scoop`。现有 `platform/unix` 还包括 iOS 和 HMOS，`platform/desktop` 还包括 Windows。两个原生源文件分别按 `darwin`、`linux` 选择。使用包内 `@Extern` 对接 `scoop_io_wait_readable_start(loop, id, fd)` 和对应取消入口，后者复用两个后端已有的 `scoop_io_request_cancel(loop, id)`。成功使用 `SCOOP_IO_DONE`，失败沿用 `NativeIoStatus` 或 `SCOOP_IO_POSIX_ERROR`。沿用现有完成记录布局。

1. 入口检查后在 `suspendCoroutine<Unit>` 中创建一个 `CallbackOperation`。由 `state.nextOperation()` 分配请求编号，先 `subscribe(job)` 再 `state.submit(operation)`。请求按操作编号匹配，不能按 fd 匹配。
2. `PendingOperation.begin` 已处理提交前取消。开始函数返回非零状态表示未接纳，直接通过 `nativeStatus` 形成一次失败，后端不得再投递。成功接纳后只由后端投递一次完成事件。
3. `Job.invokeOnCancellation` 可以来自任意线程，只选择停止原因并通知 owner。`PendingOperation` 在锁内仲裁取消与完成。原生回调仅产生事件，不直接恢复 Scoop 协程。
4. 原生监听解除后，`LoopOwner.complete` 移除操作登记，`PendingOperation.complete` 确定获胜结果、撤销取消订阅并进入 ready 队列。最后以 `completionFailure` 和 `finishUnit` 恢复。即使取消在原生就绪后、owner 取走完成事件前胜出，也要等同一个完成事件。

两件事必须分开判断。`OperationChoice` 决定向调用者交付什么，原生请求的完成决定何时可以交付。直接用 `suspendCancellableCoroutine` 的立即取消路径可能让调用者过早关闭 fd。正常的操作登记、批次与循环关闭逻辑已经覆盖在途请求，无须另建公共监听对象。

### macOS

参照 `native/darwin/timer.c`，用已有 `ScoopIoWait` 包住一次读等待。

- 经 `scoop_io_request_submit` 进入串行 I/O 队列。`scoop_io_request_start` 若发现已取消，直接结束。否则使用 `scoop_io_wait_fd(wait, fd, false, ready)` 安装一个读事件源。开始路径配对 `scoop_io_action_end`。
- read handler 只调用 `scoop_io_wait_end`。取消也通过该入口结束，重复到达由 `ended` 抑制。安装失败走 `scoop_io_wait_error`。不能在 handler 里读取 Python 的 kqueue 或关闭 fd。
- [Dispatch 取消是异步的](https://developer.apple.com/library/archive/documentation/General/Conceptual/ConcurrencyProgrammingGuide/GCDWorkQueues/GCDWorkQueues.html)。复用 `native/darwin/wait.c` 的 `source_retired`，最后一个取消处理器执行后才调用 `scoop_io_request_finish`。未创建事件源的路径可以直接完成。

### Linux

参照 `native/linux/timer.c` 和 `native/linux/tty_io.c`，使用一个 `ScoopIoRequest`，只占用一个目标槽。

- 通过 `scoop_io_request_init` 和 `scoop_io_request_queue(request, 0)` 登记，准备一次 [`io_uring_prep_poll_add`](https://man7.org/linux/man-pages/man3/io_uring_prep_poll_add.3.html)，监听 `POLLIN`。`native/linux/ring.c` 已将 `IORING_OP_POLL_ADD` 和 `IORING_OP_ASYNC_CANCEL` 列为运行条件。
- 尚未结束的目标收到 `POLLIN`、`POLLERR` 或 `POLLHUP` 时发送重新检查提示。`POLLNVAL` 按 `EBADF` 报告，负结果按原生错误处理。参见 [poll(2)](https://man7.org/linux/man-pages/man2/poll.2.html)。被取消的请求只收回在途完成，不再改变已选结果。
- 复用 `native/linux/request.c` 的 `scoop_io_request_end`。仍在队列中的目标可以摘除，已经发布的目标按原 RingEntry 提交取消。目标和[取消请求](https://man7.org/linux/man-pages/man3/io_uring_prep_cancel.3.html)的完成记录分别回收。只有 `ended` 且 `live == 0` 时由 `finish` 发布一次逻辑完成。不可在收到任意一条取消应答时提前释放借用。

## Python 宿主如何同时等待计时器和 I/O

这一段只属于 `scoop-python`。复用 [Python 单步推进](SCOOP-HOST.md)，不给 `waitReadable` 添加 Python 回调、超时参数或专用事件类型。

1. 每次 Python 步骤结束后，若还有立即工作则 `yieldCoroutine()` 再推进。有待交付结果时，先将结果安排到客体循环。没有立即工作才进入一轮结构化等待。
2. 在本轮 `coroutineScope` 中启动一个子 Job 执行 `waitReadable(selectorFd)`。若 Python 有最近截止时间，用 `loop.schedule` 安排一次相对延迟。计时器捕获本轮的子 Job，到期只取消该 Job。计时器自己的失败记在本轮并唤醒等待者。无截止时间就只等 fd。
3. 父协程等待 `child.join()`。单独取消子 Job 不取消父 Job。fd 先完成就撤销计时器。父任务取消或计时器注册失败时也在 `finally` 里清理本轮。即使 `join` 本身因取消提前退出，作用域仍要等子树真正结束。子任务的非取消错误由作用域交付，计时器错误也必须报告。已经选中的迟到计时器只能接触旧一轮的对象。
4. Python 外线程提交和 Scoop 异步回复经 [`call_soon_threadsafe`](https://docs.python.org/3/library/asyncio-eventloop.html#asyncio.loop.call_soon_threadsafe) 安排，使用客体循环的唤醒通道。验收要覆盖通知早于监听安装、等待期间到达和两轮之间到达。只承诺已验证能唤醒聚合 fd 的标准库循环。
5. 本轮作用域返回后才允许再次推进 Python 或销毁 selector。到期与 I/O 同时发生，只需推进一轮，由 Python 一起检查就绪事件和到期任务。关闭时先让等待结束，再由 Python 关闭 selector。

## 验收顺序

| 顺序 | 实验 | 通过条件 |
| --- | --- | --- |
| 1 | 在 `scoop.asyncio` 现有平台测试中验证 Dispatch 监听真实 kqueue fd、io_uring 监听真实 epoll fd | 预先就绪、安装后就绪和再次等待均可触发。内层读事件、写事件和跨线程通知可由内层正常取出。 |
| 2 | 用 pipe 或 socketpair 验证一次借用 | 数据保持未读，挂断能唤醒，空闲不重复通知。取消时不需要另写一个字节来释放等待。 |
| 3 | 覆盖订阅前已取消、提交前取消、已安装再取消、就绪与取消竞争、作用域退出 | 每次只恢复一次。返回后立即关闭并复用相同 fd 数字，旧事件不影响新操作。后端请求与循环可正常退出。 |
| 4 | 扩展 `test-platform/linux/ring.scoop` 与 macOS 对应原生测试 | 覆盖目标和取消完成的两种顺序、提交队列压力、Dispatch 已在执行的 handler 以及安装失败。使用同步通知控制先后顺序。 |
| 5 | 从另一个 Cone 调用公开扩展，再由 `scoop-python` 跑标准 asyncio 的本地 TCP 往返 | Python 计时器先到、socket 先到、两者同时到、线程回复、重复创建和关闭都能完成。无用户工作时不周期轮询。 |

第一步是平台可行性判断。若某个后端无法可靠观察聚合 fd，先记录该平台的具体限制，再决定是否需要逐 fd 的读写监听。当前提案不扩大到通用 selector。
