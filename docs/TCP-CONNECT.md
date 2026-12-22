# 让外部 EventLoop 复用主机名连接

**提案**　将 `EventLoop.connectTcp(host, port, options)` 改成有方法体的接口成员。调用者继续使用原来的两个重载。实现者只需为主机名连接提供按地址族解析、按 IP 连接和等待时长这三个操作。已有的竞速、跟踪、超时、异常和清理逻辑留在 `scoop.asyncio`。

这是[上游缺口 1](GAPS.md) 的设计，尚未实施。以下文件相对于 `scoop-base-cones/src/scoop.asyncio/`，基线为 `d5148ddabd96`。

## 接口和调用路径

`platform/desktop/event_loop.scoop`、`platform/ios/event_loop.scoop` 和 `platform/hmos/event_loop.scoop` 中采用相同的成员声明。以下为拟议接口片段。

```scoop
public suspend fun connectTcp(address: SocketAddress): AsyncTcpStream

public suspend fun connectTcp(
    host: OsString,
    port: Int,
    options: TcpConnectOptions = tcpConnectOptions()
): AsyncTcpStream = connectTcpHost(this, host, port, options)
```

`connectTcpHost` 是库内普通挂起函数。它接收 `EventLoop`，不公开新的函数、策略类型或异常构造器。保留接口成员可以沿用默认参数、接口分派和现有的 import。外部实现可以直接继承默认行为。`PythonEventLoop` 执行按地址连接时只处理已解析的 IP 和端口，不能再次进入主机名重载。

| 现有依赖 | 拟议实现 | 所在位置 |
| --- | --- | --- |
| `loop.requireJob()` | 校验循环已启动、当前绑定、Job 和取消 | `src/loop/context.scoop`、`src/loop/loop_owner.scoop` |
| `resolveOnLoop(owner, host, port, Some(family))` | `loop.resolve(host, port, Some(family))` | `src/tcp_connect_host.scoop` |
| `connectTcpOnLoop(owner, address)` | `loop.connectTcp(address)` | 同上 |
| `sleepOnLoop(owner, duration)` | `loop.sleep(duration)` | 同上 |
| `loop.post { target.resume(event) }` | 获得唯一等待者后，在锁外调用 `target.resume(event)` | `src/tcp_connect_mailbox.scoop` |

删除 desktop、iOS 和 HMOS 的三处 `PlatformEventLoop` 主机名重载，以及 desktop 和 HMOS 的两处 `RuntimeEventLoop` 主机名重载。它们目前只传入 `state` 或 `owner()`。保留每个平台现有的单地址连接、解析和定时器实现。`TcpConnectPlan`、`TcpConnectionDeadline`、`TcpConnectTrace` 和对外异常类型继续共用。

## 入口检查和恢复位置

1. 在读取端口和发送跟踪事件前，取得 `loop.executor` 验证循环寿命。把 `LoopOwner.requireJob` 里按精确 `EventLoop` 绑定检查对象身份、要求未完成 Job 及可选取消检查的部分提取为包内函数。原生操作仍先检查自己的 running 状态，默认实现对传入的 `loop` 执行相同绑定检查。端口范围仍为 0 至 65535。零超时也要经过入口检查。
2. 调用方已有 executor 时，保留目前的 `coroutineScope`。例如在 `async(workers)` 里调用时，竞速控制协程仍属于 workers，具体 I/O 归各自循环。不能要求当前 executor 与 `loop.executor` 相同。
3. 有合法 Job 和循环绑定但没有 executor 时，使用一次 `withExecutor(loop.executor)` 运行同一段作用域正文。这样即使取消从外线程触发，竞速控制协程也有明确的恢复位置。这条路径需要单独验收，常规调用无需额外切换。
4. `TcpRaceMailbox` 去掉 `LoopOwner` 参数。发送者在已有 `IoLock` 内决定排队、取走唯一等待者或拒绝，出锁后才恢复。`next()` 在同一把锁内取队首或登记等待者。注册阶段的同步完成由 core 的挂起握手处理，已经挂起的 continuation 由它保存的 execution 调度。无需增加公开 `post`，也不能为每条消息另启动协程。

保留普通 `suspendCoroutine` 加作用域取消通知。取消也向邮箱提交一个终止事件。这样一旦已接受 `Connected(stream)`，就一定有消费它或关闭它的责任方。直接取消等待者而遗弃已选中的事件会泄漏连接。

**多线程运行时有一处调度差异。** 目前 `RuntimeEventLoop` 在主机名调用入口选一次物理 reactor。改为接口调用后，每次解析、等待和按地址连接可以由各自执行时的 worker 选择 reactor。逻辑循环保持相同，每条成功的流仍由创建它的 owner 管理。算法状态只由一个控制协程更新，生产者只通过邮箱传事件。需用多 worker 测试覆盖跨 reactor 的成功、失败和关闭。

## 保留现有的连接行为

| 阶段 | 规则 |
| --- | --- |
| 解析 | 在同一结构化作用域中启动 IPv6 和 IPv4 两个解析任务。只在 IPv4 已有候选、IPv6 尚未结束且尚未发起连接时才等待 `resolutionDelay`，默认 50 ms。它不推迟第二个 DNS 查询的启动。 |
| 排序与发起 | 保留各地址族返回顺序，按完整 `SocketAddress` 去重。两族都有候选时优先 IPv6，之后尽可能交替。默认尝试间隔 250 ms，并行上限 2。失败可提前发起下一次尝试，旧间隔定时器的代号不能放行新一轮。 |
| 解析截止时间 | `resolveTimeout` 从解析开始计时。超时只结束仍未完成的地址族，为其保留 `TcpResolutionTimeoutException`，忽略迟到解析结果。已有候选仍可连接。零时长不提交 DNS。 |
| 连接截止时间 | `connectTimeout` 从第一个候选即将发起时开始，后续候选共用这一截止时间。零时长不打开 socket。超时返回包含已知失败的 `TcpConnectTimeoutException`。 |
| 跟踪 | 保持 Resolve 和 Connect 各自的开始及结束事件，每个已开始阶段最多结束一次。两阶段可能重叠。观察者抛出时停止后续回调，并走同一收尾路径。 |

仍用 `MonotonicTimeSource` 计算实际经过时间，传给后端的是剩余时长。外部循环必须按非负相对时长等待，不传递 Python 的绝对时钟值。计时事件只触发复核，判定超时沿用现有截止时间。在同一批收到了连接成功和到时通知时，成功也要通过当前 Job 与截止时间检查。

实施时同步修正 `tcp_connect_options_builder.scoop` 对 `resolutionDelay` 的说明和 `tcp_connect_options.scoop` 对 `connectTimeout` 起点的说明。当前注释容易让人以为第二个 DNS 请求要等 50 ms，或者连接时限包含之前的全部解析时间。上表以现有算法和 `tests/tcp/connect_deadlines.scoop` 的行为为准。

## 失败、取消和流的所有权

- 保持现有作用域内捕获失败、作用域退出后交付结果的边界。某个地址族的 `PlatformException` 和某个地址的连接失败分别进入失败列表。候选耗尽时抛 `TcpConnectException`，调用者可以捕获并继续使用其他任务。清理失败不得当成普通候选失败继续尝试。
- 控制协程主动停止的子任务可以静默退出。若外部操作独立取消，适配器将取消作为挂起调用的结果交回，不直接取消持有它的 Scoop Job。解析、连接或计时任务在自身 Job 仍活动时捕获 `CancellationException`，应发送 `Aborted`。否则控制协程可能永久等待已经退出的生产者。这是对现有原生实现所作假设的补充。
- 生产者拿到流后负责移交。邮箱拒收时由生产者关闭，入队后由邮箱负责，取出的第一条成功流由竞速控制协程暂存。停止时取消剩余任务，关闭邮箱中多余的流，等待所有子任务和迟到的关闭操作。关闭在取消后也要可用，允许用 `nonCancellableScope` 完成必要清理。
- 仅在收尾成功后将唯一胜者交给调用方。若取消、超时、追踪异常或清理失败阻止交付，也要关闭暂存的胜者。主失败与清理失败按原顺序组成 `ResourceUseException`。不在邮箱锁内关闭资源或调用用户代码。

## 验收

1. 沿用 `tests/tcp/connect_plan.scoop`、`connect_host.scoop`、`connect_deadlines.scoop`、`connect_deadline_resolution.scoop` 和 `connect_cancellation.scoop`。更新测试里的 `TcpRaceMailbox()` 构造。用已有的工作栅栏或可控通知触发竞态。
2. 在 `consumer-tests` 以 `EventLoop` 静态类型调用已编译库的默认重载，验证省略 options 和显式 options 两种调用。外部实现验收使用实际 Python 适配器，检查只接收按族解析、按地址连接与相对等待请求，且无需构造任何内部事件或异常。
3. 验证 IPv4 先到、IPv6 先到、一族超时、两族均失败、连接阶段零超时、观察者抛错、独立取消和父任务取消。两条成功连接几乎同时到达时，通过对端 EOF 与胜者可读写确认所有权。
4. 在单线程、独立 workers 和 `asyncRuntime` 多 reactor 下验证跨线程恢复、显式执行器归属、调用方捕获失败后仍可使用。另测有 Job 但无 executor 时的恢复及关闭。

语义依据为 Scoop 语言规范 §11.9.1 至 §11.9.3，原生接入的另一个独立提案见[借用 fd 等待可读](WAIT-READABLE.md)。
