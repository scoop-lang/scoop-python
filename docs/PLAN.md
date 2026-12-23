# 验证范围

使用方法见 [README](../README.md)。已使用 [Scoop 0.1.8 正式工具链](https://github.com/scoop-lang/scoop/releases/tag/v0.1.8) 在 macOS arm64 和 Linux x86-64 上从干净项目复验。I/O 示例和 selector 探针依赖 [scoop.asyncio 0.1.7](https://github.com/scoop-lang/scoop-base-cones/pull/33)。

| 入口 | 覆盖 |
| --- | --- |
| `python -m unittest discover -s tests` | 项目创建与已有 Cone 初始化、配置与声明错误、直接 C 导出、原生文件、平台标签、存根和独立进程 import |
| `scoopy test examples/values` | 普通库查询与生成、整数宽度、浮点、文本和字节、可空项、集合、重载、默认参数和变参 |
| 同一 values wheel | 并行根和子任务、同步与异步回调、异常对象、阻塞任务的上下文、独立取消及重复取消 |
| `scoopy test examples/io` | Python 驱动原生循环，覆盖定时器、并行调用、注册失败和取消后移除监听 |
| 同一 io wheel | Scoop 驱动 Python，覆盖 selector、跨线程、过期计时器、并发宿主、子任务清理、同一原生循环中嵌套调用，以及两种主循环下的 TCP |
| 新项目 | `new`、`inspect`、`generate`、`test`、`develop`、`sdist`、隔离构建和 `publish --dry-run`。仅本地打包 |

在 macOS arm64 分别安装生成的 values 与 io wheel，使用 CPython 3.11 到 3.15 运行 Python 测试。在 Linux x86-64 使用 CPython 3.14。测试程序从已安装包导入，运行期只依赖 Python 标准库和随包原生文件。另在 macOS 将两个独立构建的包同时导入，多个线程各自执行 `asyncio.run`，验证按值嵌套调用和垃圾回收。这个实验不涵盖跨 runtime 的对象共享。

## 范围

- [Python 提供整套 I/O 服务](IO.md#pythoneventloop) 仍是设计。现有实现提供原生 I/O 和双向主循环，纯任务树及显式回调只用 core。
- 两个独立 wheel 不应交换 Scoop 的受管对象或句柄。未验证的系统、交叉编译和解释器嵌入见[打包约束](WHEELS.md)和[宿主说明](SCOOP-HOST.md)。
- [声明选择](LSP-QUERY.md)与[类型规则](BINDINGS.md)区分查询范围和自动映射范围。需要业务语义的声明由库作者提供公开包装函数。
