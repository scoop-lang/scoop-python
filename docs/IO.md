# 让 Python 提供 Scoop I/O

先看业务代码调用的是谁。只等待传入的 Python 挂起函数时沿用[纯任务树](ASYNC.md)，Python 回调内部可以自由使用它自己的异步库。调用 `currentEventLoop()` 的既有 Scoop 库需要在执行上下文中拿到 `scoop.asyncio.EventLoop`。当前生成器对带单个 `context(loop: EventLoop)` 的公开挂起函数自动提供原生循环。若依赖间接使用 `currentEventLoop()`，可在库内加一层带该上下文的入口。下表对比当前路径和完整 Python 适配器的设计。

| 选项 | 谁实现 I/O | 谁运行 Scoop 工作 |
| --- | --- | --- |
| 纯任务树 | 不安装 Scoop I/O 服务 | PythonExecutor |
| Python 适配器设计 | Python 的 asyncio 和标准库，Scoop 侧提供接口适配器 | PythonExecutor |
| 原生循环 | 原生 PlatformEventLoop | 原生循环的执行器，由 Python 的通知回调驱动 |

完整的 PythonEventLoop 仍处于设计阶段。构建配置目前没有 `io` 开关。

## PythonEventLoop

在生成的 Scoop 桥中实现桌面 `EventLoop` 及它返回的资源接口。对应的 Python 对象由当前会话持有，按资源编号和操作编号定位。资源只允许在创建它的循环中使用。启动顺序参照 `scoop.asyncio/src/loop/single_loop.scoop`，伪代码如下。

```text
val loop: EventLoop = PythonEventLoop(pythonExecutor, session)
context(loop) {
    startDispatchedCoroutine(loop.executor, rootTask, completion)
}
```

`context` 按精确的静态类型建立键，必须绑定为 `EventLoop`。`rootTask` 仍在 `coroutineScope` 中建立活动 Job。服务检查所属循环、Job、资源是否关闭以及并发操作是否允许。适配器不调用 `PlatformEventLoop.run` 或 `attach`，不会为自身启动原生 I/O 循环。现有基础库可能仍带入原生构建依赖。

Scoop 发起请求后挂起，Python 通过与异步回调相同的通知机制取得操作和参数，完成后回复。取消通知与真实完成分开，资源在最后一次在途操作结束后关闭。常用路径的对应关系如下。

| 桌面服务 | Python 侧做法 | 必须保持的语义 |
| --- | --- | --- |
| `executor`、`sleep`、`schedule` | 同一执行器，使用 `loop.time()` 和 `call_at` | 拒绝负时长，零时长也排队。按相对时差换算，触发时复核截止时间。 |
| `resolve` | `loop.getaddrinfo` | 保留地址族、端口、IPv6 scope id 与 DNS 错误域，按 Scoop 语义去重和排序。 |
| `connectTcp(address)`、`listenTcp` | 非阻塞 socket，`sock_connect`、`sock_accept`，就绪后单次 `recv` 或 `send` | 读写可独立进行，支持短读、短写、EOF、半关闭。可写通知后仍可能需要再次等待。 |
| `connectTcp(host, port, options)` | 继承 [EventLoop 默认方法](TCP-CONNECT.md)，只把解析、按地址连接和相对等待交给 Python | 保留双栈竞速、超时、并发上限、追踪和失败列表。 |
| `bindUdp` | `sendto` 和能返回截断标志的 `recvmsg` | 每次处理一份报文，保留来源、截断标志和零长度报文。 |
| `openFile`、`metadata`、`openDirectory` | 在线程池运行 `os.open`、`stat`、`scandir` 等操作 | 还原打开选项、权限、文件位置、截断、同步数据和元数据、目录游标及关闭。 |
| `moveFile`、`deleteFile`、`createDirectories`、`createTempFile` | 平台文件操作和独占临时文件创建 | 保留不覆盖、umask、链接处理、原始路径字节和取消时对未交付文件的清理。需要原子不覆盖时使用平台原语。 |
| `openTty`、`spawnPty` | POSIX 终端、伪终端和进程接口 | 保留终端模式、读超时、窗口尺寸、子进程退出状态和回收。跨平台行为分别验收。 |

`schedule` 是同步方法。它先登记可撤销的 Scoop 状态并返回 `Disposable`，Python 再安装计时器。若撤销或当前 Job 取消先发生，即使安装消息迟到也不能发送通知。到期与撤销只选一次。选中时在 owner 线程、无调用者 Context 的普通入口中执行 completion，成功传 `None`，失败传计时器异常。`sleep` 则恢复原来的挂起上下文。

Python 端使用 [asyncio 循环的网络及 fd 接口](https://docs.python.org/3/library/asyncio-eventloop.html#watching-file-descriptors)。写一次与写完全部是两个不同的操作，不能用 `sock_sendall` 代替 `writeFrom`。正长度的流读取返回零表示 EOF。遇到 `BlockingIOError` 就重新等待。需要读写监听的功能在会话创建时检查支持情况。路径通过 `OsString` 保留原始字节，保留操作名、错误域和错误码构造 `PlatformException`。

## 取消时谁还能碰数据

1. 在 Scoop 端检查 `count` 并取得 `NativeByteBuffer.borrowReadable` 或 `borrowWritable`，保留 `NativeByteBorrow`。写操作先复制输入，读操作由 Python 返回独立字节串。第一版不让 Python 保存 Scoop 内存地址。
2. 对涉及借用和资源交接的操作使用 `suspendCoroutine` 和 `Job.invokeOnCancellation`。先登记操作再订阅，处理订阅时即同步收到取消的情况。取消发给对端，等待操作真正停止。普通的可取消挂起入口可能过早恢复。
3. 文件操作已经进入工作线程后，取消等待它的 Python Future 并不说明系统调用退出。保留底层工作及完成通知，取回实际字节数、错误或新资源。先移除就绪监听，再释放相关资源。取消获胜时关闭迟到的连接和未交付的文件。
4. 读操作将实际读到的字节拷入借用区。即使收到取消也要按真实进度执行一次 `borrow.complete(actual)`，零进度也必须结束借用。解除操作占用后才恢复调用者。已提交的结果不能被晚到的取消覆盖，清理失败保留原始错误。

完整桌面 `EventLoop` 包含上述全部方法。发布 `io = "python"` 前要跑通每一组服务和资源的行为测试。只需要特定能力的早期用户可以显式传入挂起函数，比如 `lookup`，不需要等整套适配器交付。

## 由 Python 接收原生循环的通知

[原生桥](../src/scoop_python/templates/io.scoop) 在普通 Python 循环内为每次调用执行 `eventLoop().attach(host, onClosed)`。使用 [run_with_scoop](SCOOP-HOST.md) 时同一模块内的调用共享当前宿主循环。

1. 在 Python 循环 owner 线程、已有 Scoop Job 和循环之外启动单次使用的 `PlatformEventLoop`。`EventLoopHost.isCurrentThread` 检查归属。`watch` 接收借用的 `ReadableDescriptor`，通过 Python `add_reader` 安排通知。注册栈上不得直接运行 ready。Python 只转交通知，不消费、不重置、不关闭该描述符。
2. 每个独立会话通过 `EventLoopSession.post` 提交一次根操作。子任务在结构化作用域内运行，调用失败转为本次调用的异常，其他独立的会话不受影响。
3. 外层取消或根操作退出时调用 `requestClose()`。关闭可能清掉已接纳但未执行的消息。尚未交付结果的会话在 `onClosed` 中报告原生错误或取消。
4. `EventLoopWatch.remove` 先使排队中的旧通知失效，执行 `remove_reader`，在最后一次 ready 返回后再调用一次 `onRemoved`。Python 持续驱动直到 `onClosed`，随后才能释放会话。原生后端的系统要求仍然适用。

依据为 `scoop-base-cones/src/scoop.asyncio/platform/desktop/event_loop.scoop`、`src/loop/host/host.scoop`、`src/loop/loop_mailbox.scoop`、`src/loop/scheduled_timer.scoop` 和 `scoop.platform/src/memory/native_byte_borrow.scoop`。
