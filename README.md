# scoop-python

把 Scoop 库构建成可用 `pip` 安装的 Python 包。库作者维护一份 Scoop 声明，Python 用户用 `import`、普通函数和 `await` 调用，也可以把自己的 `async def` 交给 Scoop 协程。

**当前可用**　已有 `dynamic-library` 的具名 C 导出可以自动生成 Python 函数、类型存根和本机 wheel。支持定宽整数、布尔值、单精度与双精度浮点数、无返回值。普通 `library` 的自动入口和双向异步仍在设计阶段，见[实施与验收](docs/PLAN.md)。

## 运行第一个例子

在仓库根目录使用 Python 3.11 或更新版本、Scoop 0.1.6 和 Clang。macOS 还需 Xcode 命令行工具，Linux GNU 需 readelf。工具包暂未发布，以下命令从本机项目安装。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
scoop-python build examples/calc --no-isolation -o dist
python -m pip install --no-index dist/scoop_example_calc-*.whl
python -c 'from scoop_calc import add; print(add(19, 23))'
python -m unittest discover -s tests
```

[示例配置](examples/calc/pyproject.toml) 里的 `exports` 填写 [Scoop 源码](examples/calc/src/lib.scoop) 的 C 导出名。换成自己的动态库时还要设置 `module` 和发行信息。也可用 `python -m build --wheel --no-isolation examples/calc`。如果使用隔离构建，需要先让构建环境能从本地 wheel 目录或索引找到 `scoop-python`。

安装生成的 wheel 后，Python 运行环境只需要标准库和目标平台的系统库。Linux 的本地标签为 `linux_x86_64` 或 `linux_aarch64`，未经 manylinux 兼容性验证。

## 验证原生事件循环与 Python 的配合

[selector 示例](examples/selector/) 用两个同步导出验证 `scoop.asyncio` 0.1.6 的扩展。Python 持有 selector，在每次等待期间保持 fd 有效。Scoop 定时取消一次等待，再等待 Python 的 socket 和跨线程通知。第二项检查让 Scoop 通过主机名连接 Python 的本地 TCP 监听端。

```sh
scoop-python build examples/selector --no-isolation -o dist
python -m pip install --no-index dist/scoop_selector_probe-*.whl
python -I examples/selector/check.py
```

示例仅用于验证。它为每次等待创建一个原生循环，在 Python 循环的两个步骤之间同步调用。不要在正在运行的 asyncio 任务中直接调用阻塞等待。下文描述后续的普通库和双向异步接口。

## Python 用户看到的接口

安装与本机匹配的 wheel 后，只需要 Python 和包内随附的原生文件。下面的示例演示一次完整的往返。Python 等待 Scoop 的 `score`，Scoop 等待 Python 的 `lookup`，后者又可以等待同一包中的 `twice`。

```python
import asyncio

import acme_scores as scores


async def lookup(name: str) -> int:
    await asyncio.sleep(0)
    return await scores.twice(len(name) * 10)


async def main() -> None:
    assert scores.add(19, 23) == 42
    assert await scores.score("小明", lookup) == 42


asyncio.run(main())
```

`scores.score` 是真正的 Python 协程函数，可以传给 `asyncio.create_task`、`TaskGroup` 和 `asyncio.timeout`。导入包时不创建事件循环。每次调用自动取得和归还当前循环的会话。高频调用可以用 `async with scores.session():` 跨多次等待复用同一会话。

## Scoop 作者写什么

普通 `library` Cone 可以直接提供公开的同步函数、挂起函数和挂起函数参数。工具生成一个独立的 `dynamic-library` Cone 作为 Python 入口。

```toml
# Cone.toml
schema = 1

[cone]
group = "dev.acme"
name = "scores"
version = "0.1.0"
kind = "library"
```

```scoop
package dev.acme.scores

public fun add(a: Int, b: Int): Int = a + b

public suspend fun twice(value: Int): Int {
    yieldCoroutine()
    return value * 2
}

public suspend fun score(name: String, lookup: suspend (String) -> Int): Int = lookup(name) + 2
```

把源码放在 `src/scores.scoop`，在项目根目录的 `pyproject.toml` 中列出 Python 发行信息和需要暴露的名字。无需再写参数类型、C 原型或 Python 存根。

```toml
[build-system]
requires = ["hatchling", "scoop-python"]
build-backend = "hatchling.build"

[project]
name = "acme-scores"
version = "0.1.0"
requires-python = ">=3.11"

[tool.hatch.build.targets.wheel]
bypass-selection = true

[tool.hatch.build.targets.wheel.hooks.scoop]
cone = "."
module = "acme_scores"
exports = [
    "dev.acme.scores.add",
    "dev.acme.scores.twice",
    "dev.acme.scores.score",
]
```

构建机安装 Scoop、Python 和构建前端。项目发布后，以下两条构建命令任选其一。使用命令行工具时先安装构建工具包，使用标准前端时由隔离构建环境安装插件。

```sh
scoop-python build .
python -m build --wheel
```

将目标平台的 wheel 交给用户。下面用本地目录模拟包索引。

```sh
python -m pip install --no-index --find-links dist acme-scores
python -c 'from acme_scores import add; print(add(19, 23))'
```

已经有 `dynamic-library` 的作者可以直接选择其具名 C 导出。该路径使用编译器生成的头文件，配置和边界见[绑定生成](docs/BINDINGS.md)。要导出 `suspend`，将业务函数放在普通库中供生成的入口调用。现有 C 门面仍可供其他程序使用。

## 谁驱动谁

调用方向和谁负责等待 I/O 可以分别选择。即使 Scoop 等待了 Python 回调，整个程序仍可以只由 Python 的循环驱动。

| 运行场景 | 谁等待操作系统事件 | Scoop 侧需要什么 |
| --- | --- | --- |
| 普通函数 | 无 | 已初始化的动态库 |
| Python 驱动一个或多个 Scoop 任务树，含双向异步回调 | 现有 asyncio 循环 | 默认 `io = "none"`，使用 core 的 Job 和自定义 CoroutineExecutor |
| Scoop 库调用 `currentEventLoop()`，I/O 也交给 Python | 现有 asyncio 循环 | `io = "python"`，由适配器实现 EventLoop |
| 继续使用 Scoop 原生 I/O，Python 保留主循环 | asyncio 监听 Scoop 的通知 | `io = "native"`，用 PlatformEventLoop.attach 接入 |
| Scoop 驱动 Python async | Scoop 原生 EventLoop | 用 `io = "native"` 构建后显式调用 `run_with_scoop`，详见[反向驱动](docs/SCOOP-HOST.md) |

`io` 是构建配置中 wheel hook 的可选项。默认模式不引入 Scoop 原生 I/O 循环，不要求 Python 监听文件描述符，也不要求 io_uring。业务库本身的原生依赖仍随包交付。后三种能力分阶段交付，当前边界见 [Scoop 侧缺口](docs/GAPS.md)。

## 设计入口

| 文档 | 要解决的问题 |
| --- | --- |
| [绑定生成](docs/BINDINGS.md) | 从 C 头文件或类型化的公开接口生成 Scoop 入口、Python 函数和类型存根 |
| [wheel 构建与装载](docs/WHEELS.md) | 如何选择发布文件、设置标签、处理共享 runtime、支持离线安装 |
| [双向异步](docs/ASYNC.md) | 如何只驱动任务树、反向等待 Python、处理重入和取消 |
| [Python 提供 I/O](docs/IO.md) | 如何实现 EventLoop 适配器，何时使用原生 attach |
| [Scoop 驱动 asyncio](docs/SCOOP-HOST.md) | 谁执行 Python 的 Task，如何接入定时器和任意 socket |
| [Scoop 侧缺口](docs/GAPS.md) | 哪些需要上游配合、影响哪条路径、如何验证 |
| [主机名连接扩展](docs/TCP-CONNECT.md) | 外部 EventLoop 如何复用双栈竞速、截止时间和连接清理 |
| [原生循环等待 fd 可读](docs/WAIT-READABLE.md) | 如何安全借用 Python selector 的 fd，如何将等待与定时器组合 |
| [实施与验收](docs/PLAN.md) | 已有证据、先验证的风险、交付顺序和验收场景 |

首批目标为 macOS 和 Linux GNU 的 arm64 与 x86-64，Python 3.11 起。Python 端依赖标准库的 `ctypes` 和 `asyncio`。构建工具只在构建机上安装。
