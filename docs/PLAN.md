# 验证范围

使用方法见 [README](../README.md)。已使用 [Scoop 0.1.8 正式工具链](https://github.com/scoop-lang/scoop/releases/tag/v0.1.8) 在 macOS arm64 和 Linux x86-64 上从干净项目复验。I/O 示例和 selector 探针依赖 [scoop.asyncio 0.1.7](https://github.com/scoop-lang/scoop-base-cones/pull/33)。

| 入口 | 覆盖 |
| --- | --- |
| `python -m unittest discover -s tests` | 项目创建与已有 Cone 初始化、配置与声明错误、直接 C 导出、原生文件、平台标签、存根、独立进程 import、计时器提前唤醒后的重排与取消 |
| `scoopy test examples/values` | 普通库查询与生成、整数宽度、浮点、文本和字节、可空项、集合、重载、默认参数和变参 |
| 同一 values wheel | 并行根和子任务、同步与异步回调、异常对象、阻塞任务的上下文、独立取消及重复取消 |
| `scoopy test examples/io` | Python 驱动原生循环，覆盖定时器、并行调用、注册失败和取消后移除监听 |
| 同一 io wheel | Scoop 驱动 Python，覆盖 selector、跨线程、过期计时器、并发宿主、子任务清理、同一原生循环中嵌套调用，以及两种主循环下的 TCP |
| `scoopy test examples/python_io` | 标准 asyncio 和 uvloop 分别运行同一套桌面 EventLoop 测试，覆盖最短等待时间、DNS、带作用域的 IPv6 连接、TCP、UDP、文件与目录、TTY、PTY、任务取消和关闭 |
| 新项目 | `new`、`inspect`、`generate`、`test`、`develop`、`sdist`、隔离构建和 `publish --dry-run`。仅本地打包 |

在 macOS arm64 分别安装生成的 values、io 和 python_io wheel，使用 CPython 3.11 到 3.15 运行 Python 测试。在 Linux x86-64 使用 CPython 3.14。测试程序从已安装包导入，运行期只依赖 Python 标准库和随包原生文件。另在 macOS 将两个独立构建的包同时导入，多个线程各自执行 `asyncio.run`，验证按值嵌套调用和垃圾回收。这个实验不涵盖跨 runtime 的对象共享。

python_io 在两个平台都从 sdist 构建并在独立环境安装，Linux 还验证了 auditwheel 生成的 manylinux_2_38_x86_64 包。上述各 Python 版本均通过标准 asyncio 和 uvloop 0.24.0 各 20 项测试。DNS 测试只替换目标主机的解析结果，数字地址查询交给原解析器。IPv6 测试用回环接口验证连接成功与拒连，在 `socket.connect` 处检查接口编号。

Linux 上用 strace 跟踪标准 asyncio 测试，观察到 epoll 和 pidfd 操作，未观察到 `io_uring_setup` 或 `io_uring_enter`。uvloop 测试中可见这两种调用，单独执行 `uvloop.run(asyncio.sleep(0))` 也能观察到。

取消场景覆盖读取过程中取消、取消后才交付的连接与临时文件，检查已完成的读取进度和清理结果。在两个平台上额外用 uvloop 各运行 80 组 TCP、UDP 与取消操作，结束后打开的 fd 数量与开始时相同。四个线程分别运行自己的 uvloop 循环也通过了验证。

## Linux 桌面 wheel

使用 [Scoop 0.1.9 开发版](https://github.com/scoop-lang/scoop/pull/435) 在 Debian 13 x86-64 上构建 Scoop UI 示例。[本机部署](WHEELS.md#linux-桌面部署)使用 `scoopy build` 或 `scoopy publish --no-manylinux --dry-run`。两条路径生成的 `linux_x86_64` wheel 都只随附绑定库和 Scoop runtime，两者的 RUNPATH 均为 `$ORIGIN`。

| 安装环境 | Debian 13 构建的本机 wheel |
| --- | --- |
| Debian 13，GTK 4.18，CPython 3.13 | 通过 |
| Ubuntu 26.04，GTK 4.22，CPython 3.14 | 通过 |
| Ubuntu 24.04，GTK 4.14，CPython 3.12 | 缺少 `gdk_device_get_active_layout_index`，导入失败 |

在前两个环境中，离线安装同一份从 sdist 构建的 wheel。X11 / Xvfb 下验证标准 asyncio 和 uvloop 0.24.0 的后台计算、按钮点击、非主线程调用、回调异常及重复启动。交换系统 GTK 与 Python 模块的加载顺序后，窗口均显示 42，进程中只加载一份 GTK。反向测试中，Ubuntu 26.04 构建的 wheel 引用了 `GLIBC_2.43`，无法在 Debian 13 上导入。

同一项目在 Debian 13 上默认执行 `scoopy publish --dry-run`，auditwheel 6.8.2 生成的 `manylinux_2_39_x86_64` wheel 通过导入检查，但随附了 94 个额外的共享库。启动窗口时观察到包内和系统的 GIO、Pango、EGL 被同时加载。Debian 13 报 GObject 类型重复注册并且 GLES 上下文创建失败，Ubuntu 26.04 注册 `GtkIMContext` 时卡住。该包未上传。

[ELF 回归测试](../tests/test_elf.py) 在没有显示服务器时也能检查两种加载顺序下 GTK 和 Pango 的符号地址是否相同。还覆盖私有库递归收集、同名库优先级、环境变量、搜索路径和架构错误。未安装 GTK 4 时只跳过 GTK 用例。

## 范围

- [Python 提供 I/O](IO.md#pythoneventloop) 使用宿主的 asyncio 循环。终端和伪终端的控制操作仍使用平台库。
- 两个独立 wheel 不应交换 Scoop 的受管对象或句柄。未验证的系统、交叉编译和解释器嵌入见[打包约束](WHEELS.md)和[宿主说明](SCOOP-HOST.md)。
- [声明选择](LSP-QUERY.md)与[类型规则](BINDINGS.md)区分查询范围和自动映射范围。需要业务语义的声明由库作者提供公开包装函数。
