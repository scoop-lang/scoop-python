# Scoop 侧缺口

**优先讨论两件事**。Python 提供 I/O 时，让外部 EventLoop 复用现有的主机名连接算法。Scoop 负责等待时，让原生循环等待 Python selector 的单个文件描述符可读。这两件事互相独立，都不阻塞 Python 驱动纯任务树。

以下结论基于[已核对的版本](PLAN.md)。路径以 `scoop-base-cones/src/` 为起点，工具链路径以 `scoop/` 为起点。这里列的是设计输入，没有修改上游规范或实现。

## 已有能力

| 用例 | 可以用的接口 | 仍由 scoop-python 完成的工作 |
| --- | --- | --- |
| Python 调同步函数 | `dynamic-library`、C 导出、`scoop_module_load` 和 `scoop_module_symbol` | 生成函数、转换参数和错误、打包、装载 |
| Python 调挂起函数 | 独立消费普通库的 `.slib`，在 Scoop 内调用 `suspend` | 生成普通 C 提交入口，返回真正的 Python 协程 |
| Python 只驱动任务树 | core 的 `CoroutineExecutor`、`startDispatchedCoroutine`、`coroutineScope` 和 `Job` | 工作队列、唤醒、阻塞工作和生命周期 |
| Scoop 等待 Python 回调 | 挂起函数参数、可取消 continuation、普通 FFI 回调 | Python Task 登记、返回值、错误和取消确认 |
| Python 主循环继续使用原生 Scoop I/O | `PlatformEventLoop.attach`、`EventLoopHost` 和 `EventLoopSession` | 监听通知、提交请求、关闭时等移除完成 |
| Scoop 驱动 Python 的就绪队列与定时器 | `eventLoop().run`、`EventLoop.schedule`、挂起与跨线程恢复 | Python 单步运行、计时同步、唤醒和退出 |

前四项当前没有发现必须新增的语言或 runtime 能力。小实验已覆盖跨线程唤醒、嵌套调用和取消，完整实现还需验证 GC 压力、多请求竞争与退出。无需公开编译器内部的 suspend ABI。

## 明确影响完整 I/O 的两处缺口

### 1. 外部 EventLoop 无法等价复用按主机名连接 TCP 的逻辑

- **影响**　[Python 提供 I/O](IO.md) 的 `connectTcp(host, port, options)`。按 IP 地址连接、单独 DNS、定时器和 Python 挂起回调不受影响。
- **依据**　`scoop.asyncio/platform/desktop/event_loop.scoop` 要求实现两个连接重载。`scoop.asyncio/src/tcp_connect_host.scoop` 的 `connectTcpHostOnLoop` 和竞速逻辑依赖内部 `LoopOwner` 及其邮箱。`tcp_connect_options.scoop` 的聚合失败和超时异常、`tcp_connect_trace.scoop` 的 `TcpConnectEvent` 使用内部构造器。外部 Cone 即使自行编写连接算法也无法按当前接口构造全部结果。
- **[设计提案](TCP-CONNECT.md)**　将主机名重载改为 `EventLoop` 默认方法。库内算法调用 `resolve`、`connectTcp(address)` 和 `sleep`，通过已有 continuation 恢复。保留内部事件和异常的构造权，原生与外部实现复用同一份策略。无需公开 `LoopOwner`。
- **验证**　让一个外部 Cone 的适配器与原生循环跑同一组双栈竞速测试。覆盖解析延迟、并行上限、阶段超时、跟踪事件、全部失败、获胜后关闭其余连接以及取消期间返回的连接。

### 2. 原生循环缺少对外部 fd 的可取消等待

- **影响**　[Scoop 驱动 asyncio](SCOOP-HOST.md) 且要求同一线程、同一个系统等待点处理 Python 自有 socket、管道或 selector 的场景。只推进就绪工作、定时器和显式 Scoop I/O 代理可以先做。
- **依据**　`scoop.asyncio/src/loop/host/host.scoop` 中 `EventLoopHost.watch` 的实现者是外部宿主，监听对象是 Scoop 发出的通知。方向相反。`AsyncTcpStream` 等面向已由 Scoop 管理的操作，不能注册 Python 已经拥有的任意 fd。已检查的桌面公开接口里没有对应的注册与撤销方法。
- **[设计提案](WAIT-READABLE.md)**　在 `scoop.asyncio.host` 提供 macOS 和 Linux 的 `PlatformEventLoop.waitReadable(fd)` 扩展。Python 自己维护 kqueue 或 epoll，Scoop 只等它的聚合描述符可读。等待期借用，不消费或关闭。取消或完成返回后，后端不再访问该 fd。无需改通用 `EventLoop` 或 `scoop.platform`。
- **验证**　用 Python socketpair 覆盖读、写满后重新可写、对端关闭、跨线程唤醒和撤销时恰好就绪。等待被取消后立即关闭并复用 fd 数字，验证没有旧事件交付到新注册。空闲时应停止唤醒。若无法嵌套等待 selector，再评估对任意 fd 的读写监听和同步撤销。
- **已有证据**　[原生后端实测](WAIT-READABLE.md#原生后端实测) 已确认 Dispatch 能等待 Python kqueue，io_uring 能等待 Python epoll。两端均通过读写、跨线程唤醒、取消后 fd 复用和本地 TCP 往返。还缺 Scoop 侧的公开挂起入口和 Job 取消集成。

## 需要取舍的上游改进

| 场景和优先级 | 当前限制及依据 | 最小建议与验证 |
| --- | --- | --- |
| 只把部分 Scoop I/O 交给 Python，按需讨论 | 桌面 `EventLoop` 同时要求文件、目录、UDP、TCP、TTY、PTY 等。单独实现 sleep 和 DNS 不能直接满足现有接口。 | 先用显式挂起回调，或交付完整适配器。如果确有现成消费者只需少量能力，再讨论这些 API 是否能只依赖所需接口。避免给其余方法加会在运行时失败的空实现。 |
| 只用接口却希望不带原生后端，体积问题 | `scoop.asyncio/Cone.toml` 同时选择接口与原生源文件，Linux 包含 liburing。未启动原生循环与最终包是否携带后端代码是两件事。 | 先测目标文件和 wheel 的实际依赖。确认存在不必要的构建或分发成本后，再由基础库决定能否分离接口和原生后端，确保同一 EventLoop 类型身份和已有调用方式。 |
| 普通库的自动绑定，构建工具维护成本 | `compiler/slib/src/compile_dependencies.rs` 提供类型化 Rust 读取能力。现有动态库头文件不能表达挂起效果、回调形状和所有权。 | 初期使用版本匹配的读取器。若随工具链升级的成本明显，再讨论从现有 driver 输出公开声明、类型引用、参数名及执行效果。用 README 项目验证两种函数及挂起回调。 |
| 收集可安装的原生依赖，构建便利性 | 实测 `kind=dynamic-library` 有 `output/header/slib`，而 `native_outputs` 为空时目录里仍有共享 runtime。该字段不能直接用作部署清单。 | 先由打包端检查 Mach-O 和 ELF 依赖。如果增加 CLI 输出，列出链接阶段已经确定的根、runtime 和随附动态库即可。用一个带共享依赖的 wheel 做离线安装验证。 |
| 同一进程导入多个独立构建的 wheel，发布兼容性 | `docs/specs/SCOOP-RUNTIME-SPEC.md` §2.8 要求相同 runtime 和共同提供方。不同 wheel 自带的私有副本可能冲突。 | 首版把相互使用的库放进同一发行包。确需分发多个包时先试共享的 runtime 和公共依赖发行包，验证两个导入顺序及不兼容时的诊断，再判断是否需要调整链接布局。保留现有类型与堆一致性约束。 |

## 不应误报为 Scoop 缺口的事项

- 主循环单步运行、TimerHandle 追踪、Python 回调重入、ContextVar 传播、解释器退出和第三方 asyncio 循环兼容性均在 Python 侧验证。
- `EventLoopSession.post` 在关闭时允许丢弃尚未执行的消息。桥自己追踪请求，先停止接纳新请求并等待已有请求收尾，再调用 `requestClose`。这条路径不要求修改现有关闭语义。
- `NativeByteBuffer` 的借用和 `NativeByteBorrow.complete`、`PlatformException`、`IpAddress.fromByteArray` 等已有公开入口。目前没有证据要求为桥在 `scoop.platform` 增设裸指针或放宽所有权。
- 让一个独立 Scoop 可执行文件初始化 CPython，需要解释器嵌入和发布方案。这与从已运行的 Python 进程把主循环交给 Scoop 可以分开交付。
