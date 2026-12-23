# Scoop 侧缺口

[scoop.asyncio 0.1.6](https://github.com/scoop-lang/scoop-base-cones/pull/31) 提供了主机名连接和原生描述符等待。[0.1.7](https://github.com/scoop-lang/scoop-base-cones/pull/33) 将主机名连接改为可跨 Cone 继承的挂起默认方法。Python 驱动纯任务树只依赖 core。

## 已有能力

| 用例 | 可以用的接口 | scoop-python 的职责 |
| --- | --- | --- |
| Python 调同步函数 | `dynamic-library`、C 导出、`scoop_module_load` 和 `scoop_module_symbol` | 生成函数、转换参数和错误、打包、装载 |
| Python 调挂起函数 | 独立消费普通库的 `.slib`，在 Scoop 内调用 `suspend` | 生成普通 C 提交入口，返回真正的 Python 协程 |
| Python 只驱动任务树 | core 的 `CoroutineExecutor`、`startDispatchedCoroutine`、`coroutineScope` 和 `Job` | 工作队列、唤醒、阻塞工作和生命周期 |
| Scoop 等待 Python 回调 | 挂起函数参数、可取消 continuation、普通 FFI 回调 | Python Task 登记、返回值、错误和取消确认 |
| Python 主循环继续使用原生 Scoop I/O | `PlatformEventLoop.attach`、`EventLoopHost` 和 `EventLoopSession` | 监听通知、提交请求、关闭时等移除完成 |
| Scoop 驱动 Python 的就绪队列与定时器 | `eventLoop().run`、`EventLoop.schedule`、挂起与跨线程恢复 | Python 单步运行、计时同步、唤醒和退出 |

上表六项在生成的 wheel 中已有实现。[示例](../examples/values/)覆盖跨线程唤醒、嵌套调用和双向取消。无需公开编译器内部的 suspend ABI。

## 已补齐的两项能力

### 外部 EventLoop 可以复用主机名连接逻辑

在 [Python 提供 I/O](IO.md) 的模式下，适配器按地址族解析、按 IP 连接并提供相对等待。`scoop.asyncio` 0.1.7 的 [EventLoop 默认方法](TCP-CONNECT.md) 允许外部循环直接继承库内的双栈竞速逻辑。延迟、超时、跟踪、异常和未交付连接的处理都保留在库内。[适配器测试](../examples/python_io/python-tests/) 已覆盖解析器独立取消、未交付连接、在途读取和临时文件清理。

### 原生循环可以等待外部 fd

在 [Scoop 驱动 asyncio](SCOOP-HOST.md) 的模式下，借用 Python selector 的聚合描述符，调用 [`scoop.asyncio.host.waitReadable`](WAIT-READABLE.md)。macOS 使用 Dispatch，Linux 使用 io_uring。等待返回或抛出后，后端不再访问该 fd。事件由 Python 自己取走。`run_with_scoop` 已将这一操作与定时器、单步运行及关闭流程组合。

## 普通库绑定需要的 LSP 查询

[缺口清单](LSP-QUERY.md#lsp-缺口清单)中的请求已由 `scoop-lsp query exports` 提供。`scoopy` 从消费方一次查询公开路径、重载、声明身份、挂起效果及递归类型。生成 Scoop 入口、Python 类型映射、异步会话和 wheel 打包均由 scoop-python 负责。

## 需要取舍的上游改进

| 场景和优先级 | 当前限制及依据 | 最小建议与验证 |
| --- | --- | --- |
| 只把部分 Scoop I/O 交给 Python，按需讨论 | 桌面 `EventLoop` 同时要求文件、目录、UDP、TCP、TTY、PTY 等。单独实现 sleep 和 DNS 不能直接满足现有接口。 | 可用显式挂起回调或现有完整适配器。如果确有现成消费者只需少量能力，再讨论这些 API 是否能只依赖所需接口。避免给其余方法加会在运行时失败的空实现。 |
| 只用接口却希望不带原生后端，体积问题 | `scoop.asyncio/Cone.toml` 同时选择接口与原生源文件，Linux 包含 liburing。未启动原生循环与最终包是否携带后端代码是两件事。 | 先测目标文件和 wheel 的实际依赖。确认存在不必要的构建或分发成本后，再由基础库决定能否分离接口和原生后端，确保同一 EventLoop 类型身份和已有调用方式。 |
| 收集可安装的原生依赖，构建便利性 | 实测 `kind=dynamic-library` 有 `output/header/slib`，而 `native_outputs` 为空时目录里仍有共享 runtime。该字段不能直接用作部署清单。 | 先由打包端检查 Mach-O 和 ELF 依赖。如果增加 CLI 输出，列出链接阶段已经确定的根、runtime 和随附动态库即可。用一个带共享依赖的 wheel 做离线安装验证。 |
| 同一进程导入多个独立构建的 wheel，发布兼容性 | `docs/specs/SCOOP-RUNTIME-SPEC.md` §2.8 要求相同 runtime 和共同提供方。不同 wheel 自带的私有副本可能冲突。 | 首版把相互使用的库放进同一发行包。确需分发多个包时先试共享的 runtime 和公共依赖发行包，验证两个导入顺序及不兼容时的诊断，再判断是否需要调整链接布局。保留现有类型与堆一致性约束。 |

## 不应误报为 Scoop 缺口的事项

- 主循环单步运行、TimerHandle 追踪、Python 回调重入、ContextVar 传播、解释器退出和第三方 asyncio 循环兼容性均在 Python 侧验证。
- `EventLoopSession.post` 在关闭时允许丢弃尚未执行的消息。每次调用独立接入一个会话，由 `onClosed` 确认尚未启动的请求已撤销。这条路径不要求修改现有关闭语义。
- `NativeByteBuffer` 的借用和 `NativeByteBorrow.complete`、`PlatformException`、`IpAddress.fromByteArray` 等已有公开入口。目前没有证据要求为桥在 `scoop.platform` 增设裸指针或放宽所有权。
- 让一个独立 Scoop 可执行文件初始化 CPython，需要解释器嵌入和发布方案。这与从已运行的 Python 进程把主循环交给 Scoop 可以分开交付。
