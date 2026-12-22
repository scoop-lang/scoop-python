# 实施顺序和验收

当前仓库只交付设计。下列实验用仓库外的 Scoop、C 和 Python 探针验证关键接口。没有发布 `scoop-python`、构建插件或业务 wheel，没有改动编译器和基础库。

## 已经验证了什么

阅读基线为 Scoop `44b21db75ea8` 和 scoop-base-cones `d5148ddabd96`。实测编译器为本机已有的 Scoop 0.1.5，驱动报告 `0acd5fae7bb8`，配套 sysroot 和 release 动态链接。编译器二进制与所读仓库提交有差别。原生双向实验环境为 macOS arm64。

| 实验 | 结果 | 证据边界 |
| --- | --- | --- |
| 普通库与独立动态库 | [README](../README.md) 的 Scoop 代码通过格式检查和 `scoop check`，能生成 `.slib`。另一个动态库按版本和产物路径消费它，能编译 `suspend` 函数及挂起函数参数，头文件含 `int32_t demo_add(int32_t arg0, int32_t arg1)`。 | 验证跨 Cone 调用和 C 导出。未实现 HIR 自动读取和代码生成。 |
| 同步 wheel | 用 Hatchling 1.33.0 的临时自定义 hook，Python 3.14 构建，Python 3.15 新虚拟环境用 pip 离线安装。隔离模式下 `import acme_scores` 后 `add(19, 23)` 返回 42。 | 使用手写 ctypes 绑定和现成根库。包为 `py3-none-macosx_15_0_arm64`，只包含一个导入目录和 dist-info。未发布命名插件。 |
| 纯任务树与异步回调 | Python 3.12、3.13、3.14、3.15 上用 `scoop_module_load` 加载，只依赖示例 library 与 core。根作用域启动一个 `async` 子任务，挂起等待 Python，Python 再启动一个 `twice` 根。普通回复和工作线程回复都得到 42。 | 主线程逐个执行排队工作。用字符串字符数作为回调参数，单个在途回调。未覆盖通用字符串转换、生产队列或并发多会话。 |
| 取消与迟到回复 | 在挂起后先 `Job.cancel()`，紧跟的 `tryResume` 返回 false，根报告取消。各轮低层完成计数为 3，活动登记归零。 | 验证底层取消选择。Python 任务的取消确认、重复取消和阻塞资源回收仍需组合测试。 |
| 反向单步 | Python 3.11 至 3.15 使用 `stop()` 后 `run_forever()`，`await asyncio.sleep(0)` 后续工作留到下一轮，能处理到期计时器和外线程通知。 | 3.11 在 Linux arm64 容器，其余在 macOS arm64。单步使用标准库循环。 |
| Scoop 原生循环推进 Python | macOS 上用 `eventLoop().run` 执行另一个 Scoop 定时子任务，并在 owner 线程回调 Python。客体依次进入、让出、等待 12 毫秒计时器并返回 21。Scoop 子任务返回 21，合计 42。在 Python 3.12 至 3.15 通过。 | 宿主按单个 Python 计时器请求执行 `yieldCoroutine` 或 `sleep`。未实现通知与计时器的任意竞争、完整关闭或 socket 集成。 |
| [聚合描述符](WAIT-READABLE.md#原生后端实测) | macOS Dispatch 和 Linux io_uring 直接等待 Python kqueue 和 epoll。读写、跨线程唤醒、取消后复用 fd 和 50 次带计时器的 TCP 往返均通过。 | 使用现有 C 后端和仓库外单次监听探针。macOS 读空后重新等待时可能额外唤醒，本轮查询可为空。未接入 Scoop Job 和公开扩展。 |

同步装载还单独覆盖过 macOS 和 Linux arm64。一个 Linux 样本依赖 glibc 2.38，在 2.36 上加载失败，在 2.43 上成功。原生测试也见过 runtime 不兼容返回 6 和初始化失败返回 3。这些是特定样本的结果，不能外推成整个工具链的系统要求。

## 交付切片

| 顺序 | 交付目标 | 验收重点 |
| --- | --- | --- |
| 1 | 从已有 C 导出自动生成第一个可安装的 wheel | 由同一配置走 CLI 和 PEP 517。按目标头文件调用加法、检查存根、拒绝未知入口和调用约定。干净环境离线安装，工作目录与项目无关。 |
| 2 | 普通 library 自动绑定 | 用跨 Cone HIR 生成独立根和 Python 函数。无须手写 `@Export`。验证整数边界、含零的文本与字节、可空结果、异常和错误诊断。 |
| 3 | Python 驱动任务树，双向等待 | 直接运行 README 示例。覆盖多个根、并发子任务、yield、阻塞任务、Python 回调同步及异步失败、反向再次调用、取消和关闭。本阶段不依赖原生 EventLoop。 |
| 4 | 沿用原生 I/O | `attach` 接入现有 Python 循环。测试注册失败、关闭时尚未开始的请求、ready 栈内关闭、撤销通知完成顺序、真实 TCP 和定时器。 |
| 5 | Python 实现 Scoop EventLoop | 与原生实现跑相同的资源行为测试。先处理[主机名连接缺口](TCP-CONNECT.md)，再交付完整桌面服务，覆盖短写、EOF、UDP 截断、文件取消、TTY 和 PTY 回收。 |
| 6 | Scoop 拥有主循环 | 先交付就绪工作、计时器、跨线程唤醒和双向等待。接入[聚合描述符等待](WAIT-READABLE.md)的公开挂起入口，然后用标准 asyncio socket、管道与本地 TCP 客户端验证网络兼容性。 |

第 5 和第 6 项的上游验证可以各自开展。反向循环不依赖 PythonEventLoop 的实现。若产品优先需要 Scoop 宿主，可在第 3 项共用的回调协议完成后先做第 6 项。

## 必测组合

- **发布**　从全新虚拟环境安装最终 wheel。检查两次 import、非 ASCII 安装路径、运行期无 SDK 依赖、实际动态库解析位置、平台标签和最低支持系统。验证两个根共享同一运行时的成功路径，以及私有副本冲突能给出清晰错误。
- **调度**　确认工作不在投递栈内执行，外线程回复回到正确 owner，连续让出仍允许 Python 回调运行。检查空闲不轮询、跨循环对象被拒绝、嵌套回调没有递归泵、使用独立 ContextVar 的请求互不污染。
- **取消**　分别在 Job 安装前、Python Task 进入前、工作线程执行中、回复已提交和关闭中取消。等待两侧 finally，核对每个操作的完成次数和借用回收。同步异常、清理失败、延迟回复和吞掉取消的回调都必须有可观察结果。
- **生命周期**　覆盖两次 `asyncio.run`、重复创建及关闭会话、解释器正常退出、阻塞操作结束和 GC 压力下跨语言对象保活。只在必要的 GC 用例中施压。对预期会触发进程级错误的装载用例使用独立子进程。
