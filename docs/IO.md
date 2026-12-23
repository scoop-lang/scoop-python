# 让 Python 提供 Scoop I/O

如果 Scoop 只需要等待传入的 Python 异步函数，使用[纯任务树](ASYNC.md)即可。需要 `scoop.asyncio.EventLoop` 的库可以在打包时选择由谁执行 I/O，业务函数签名和 Python 调用方式保持不变。

| 选项 | 谁实现 I/O | 谁运行 Scoop 工作 |
| --- | --- | --- |
| 纯任务树 | 不安装 Scoop I/O 服务 | PythonExecutor |
| Python 适配器 | Python 的 asyncio 和标准库，Scoop 侧提供接口适配器 | PythonExecutor |
| 原生循环 | 原生 PlatformEventLoop | 原生循环的执行器，由 Python 的通知回调驱动 |

## 构建选择

```toml
[tool.hatch.build.targets.wheel.hooks.scoop]
module = "python_io"
exports = "*"
io = "python"
```

默认 `io = "native"`。只有声明单个 `context(loop: EventLoop)` 的公开挂起函数自动接入原生循环，其他挂起入口只运行任务树。

选择 `io = "python"` 时，普通 `library` 需要依赖 `scoop:scoop.asyncio` 0.1.7，至少导出一个挂起函数。生成器为所有挂起入口绑定服务，包括只在依赖内部通过 `contextOrNone<EventLoop>()` 查询的入口。同步导出不创建循环。每次调用使用当前 Python 循环上的独立会话。这个配置不生成反向宿主 `run_with_scoop`。

[示例项目](../examples/python_io/)可以直接运行 `scoopy test examples/python_io`。宿主支持范围为 macOS 和 Linux glibc 上的 CPython 3.11+。网络和终端依赖 asyncio 的 socket 方法和 fd 读写监听。PTY 的子进程退出通知在 macOS 使用 kqueue 的进程事件，在 Linux 使用 `os.pidfd_open`，需要内核和运行环境允许该调用。两端都由 asyncio 监听就绪事件。TTY 和 PTY 的打开、模式、尺寸和进程回收复用 [scoop.platform 接口](../src/scoop_python/templates/python/terminal.c)。

## PythonEventLoop

[生成的 Scoop 入口](../src/scoop_python/templates/python/loop.scoop) 先通过 `PythonExecutor` 启动根协程，再以静态类型 `EventLoop` 绑定 `PythonLoop`。这保证 `currentEventLoop()`、子任务及用户代码声明的上下文取得同一个对象。业务函数运行在 `coroutineScope` 中，资源只允许在所属循环的活动 Job 内使用。这个后端不调用 `PlatformEventLoop.run` 或 `attach`。构建时仍使用完整的 `scoop.asyncio` 依赖。

[Python 会话](../src/scoop_python/_asyncio.py) 持有 socket、文件和目录游标。[Scoop 请求](../src/scoop_python/templates/python/requests.scoop) 通过一次性句柄传递操作和独立复制的参数，取消通知与完成回复分开。资源在最后一项操作及其借用结束后关闭。

| 桌面服务 | Python 侧做法 | 必须保持的语义 |
| --- | --- | --- |
| `executor`、`sleep`、`schedule` | 同一执行器，按 `time.monotonic_ns()` 计算截止时间，使用宿主循环的 `call_at` 排队 | 拒绝负时长，零时长也排队。唤醒后复核截止时间，提前唤醒时重新排队。 |
| `resolve` | `loop.getaddrinfo` | 按解析器原序返回，保留地址族、端口、IPv6 scope id、DNS 错误域和 EAI_SYSTEM 的系统错误码。 |
| `connectTcp(address)`、`listenTcp` | 非阻塞 socket，带作用域的 IPv6 地址直接调用 `connect`，其余使用 `sock_connect`。接受连接使用 `sock_accept` | 保留接口编号。读写可独立进行，支持短读、短写、EOF、半关闭。可写通知后仍可能需要再次等待。 |
| `connectTcp(host, port, options)` | 继承 [EventLoop 默认方法](TCP-CONNECT.md)，只把解析、按地址连接和相对等待交给 Python | 保留双栈竞速、超时、并发上限、追踪和失败列表。 |
| `bindUdp` | `sendto` 和能返回截断标志的 `recvmsg` | 每次处理一份报文，保留来源、截断标志和零长度报文。 |
| `openFile`、`metadata`、`openDirectory` | 在线程池运行 `os.open`、`stat`、`scandir` 等操作 | 还原打开选项、权限、文件位置、截断、同步数据和元数据、目录游标及关闭。 |
| `moveFile`、`deleteFile`、`createDirectories`、`createTempFile` | Python 工作线程执行路径操作，移动复用 `Path.moveTo`，临时文件使用 `mkstemp` | 移动时支持原子不覆盖。保留 umask、链接处理和原始路径字节，取消时清理未交付的临时文件。 |
| `openTty`、`spawnPty` | 复用 scoop.platform 的终端所有权、原始模式和子进程控制，asyncio 监听借用的 fd | 保留终端模式、读超时、窗口尺寸、子进程退出状态和回收。 |

`schedule` 是同步方法。它先登记可撤销的 Scoop 状态并返回 `Disposable`，Python 再安装计时器。若撤销或当前 Job 取消先发生，即使安装消息迟到也不能发送通知。到期与撤销只选一次。选中时在 owner 线程、无调用者 Context 的普通入口中执行 completion，成功传 `None`，失败传计时器异常。通知函数抛出的异常会取消对应的 Scoop 任务树，清理结束后传回 Python。`sleep` 则恢复原来的挂起上下文。

计时器和 TTY 读超时都从提交请求时开始计时。只在登记回调时把剩余时间换算到 `loop.time()`。uvloop 的时钟以毫秒为单位，短延迟可能被舍入为零。首次登记保留原始精度，提前唤醒后重试的延迟至少为 1 ms，避免反复立即唤醒。撤销操作会取消最新登记的回调。

Python 端使用 [asyncio 循环的网络及 fd 接口](https://docs.python.org/3/library/asyncio-eventloop.html#watching-file-descriptors)。有些循环会在 `sock_connect` 内部重新解析数字地址，丢失 IPv6 接口编号。对于非零 scope id，适配器把完整的四元组交给非阻塞 socket。连接进行中时由宿主循环等待可写，再读取 `SO_ERROR` 判断是否成功。

写一次与写完全部是两个不同的操作，不能用 `sock_sendall` 代替 `writeFrom`。正长度的流读取返回零表示 EOF。遇到 `BlockingIOError` 就重新等待。使用读写监听时会报告宿主循环的注册错误。路径通过 `OsString` 保留原始字节，保留操作名、错误域和错误码构造 `PlatformException`。

## 取消时的借用和资源归属

1. 在 Scoop 端检查 `count` 并取得 `NativeByteBuffer.borrowReadable` 或 `borrowWritable`，保留 `NativeByteBorrow`。写操作先复制输入，读操作由 Python 返回独立字节串。Python 不持有缓冲区指针。
2. 对涉及借用和资源交接的操作使用 `suspendCoroutine` 和 `Job.invokeOnCancellation`。先登记操作再订阅，处理订阅时即同步收到取消的情况。取消发给对端，等待操作真正停止。
3. 文件操作向线程池提交，直接取消线程池的 Future。已在执行的系统调用仍需等待完成，取回实际字节数、错误或新资源。DNS 查询也等待解析器返回。先移除就绪监听，再释放相关资源。取消获胜时关闭迟到的连接和未交付的文件。
4. 读操作将实际读到的字节拷入借用区。即使收到取消也要按真实进度执行一次 `borrow.complete(actual)`，零进度也必须结束借用。解除操作占用后才恢复调用者。已提交的结果不能被晚到的取消覆盖，清理失败保留原始错误。

作用域等待子任务退出，逐个关闭未显式释放的资源，撤销剩余的计时器，最后才释放 Python 回调。测试见 [python_io](../examples/python_io/)。

## 由 Python 接收原生循环的通知

[原生桥](../src/scoop_python/templates/io.scoop) 在普通 Python 循环内为每次调用执行 `eventLoop().attach(host, onClosed)`。使用 [run_with_scoop](SCOOP-HOST.md) 时同一模块内的调用共享当前宿主循环。

1. 在 Python 循环 owner 线程、已有 Scoop Job 和循环之外启动单次使用的 `PlatformEventLoop`。`EventLoopHost.isCurrentThread` 检查归属。`watch` 接收借用的 `ReadableDescriptor`，通过 Python `add_reader` 安排通知。注册栈上不得直接运行 ready。Python 只转交通知，不消费、不重置、不关闭该描述符。
2. 每个独立会话通过 `EventLoopSession.post` 提交一次根操作。子任务在结构化作用域内运行，调用失败转为本次调用的异常，其他独立的会话不受影响。
3. 外层取消或根操作退出时调用 `requestClose()`。关闭可能清掉已接纳但未执行的消息。尚未交付结果的会话在 `onClosed` 中报告原生错误或取消。
4. `EventLoopWatch.remove` 先使排队中的旧通知失效，执行 `remove_reader`，在最后一次 ready 返回后再调用一次 `onRemoved`。Python 持续驱动直到 `onClosed`，随后才能释放会话。原生后端的系统要求仍然适用。

依据为 `scoop-base-cones/src/scoop.asyncio/platform/desktop/event_loop.scoop`、`src/loop/host/host.scoop`、`src/loop/loop_mailbox.scoop`、`src/loop/scheduled_timer.scoop` 和 `scoop.platform/src/memory/native_byte_borrow.scoop`。
