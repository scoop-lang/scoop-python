# scoop-python

把普通 Scoop 库编译成 Python 可以直接安装的 wheel。作者指定公开函数，`scoopy` 从配套的 `scoop-lsp` 取得签名，生成动态库、Python 包装和类型存根。安装 wheel 后，只用 Python 标准库就能加载包内的 Scoop runtime。

## 从零开始

普通库需要带 `query exports` 的 Scoop 0.1.8 或更新版本、Clang 和 Python 3.11+。先确认 `scoop`、`scoop-lsp` 和 `scoop-pm` 来自同一工具链。支持本机 macOS 和 Linux glibc 的 arm64、x86-64 构建。

从本仓库根目录安装开发版。使用 PyPI 上的发行版时，将安装命令换成 `python -m pip install scoop-python`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
scoopy new my-scores
cd my-scores
scoopy inspect
scoopy test
scoopy develop
```

项目中的 `src/api.scoop` 只需要普通声明。

```scoop
package local.my_scores

public fun add(a: Int, b: Int): Int = a + b

public suspend fun score(name: String, lookup: suspend (String) -> Int): Int = lookup(name) + 2
```

`scoopy develop` 将本次构建的 wheel 安装到激活的环境。修改 Scoop 代码后重新执行它，重启使用旧动态库的 Python 进程。

```python
import asyncio
import my_scores

async def lookup(name: str) -> int:
    await asyncio.sleep(0)
    return my_scores.add(len(name), 35)

assert my_scores.add(a=19, b=23) == 42
assert asyncio.run(my_scores.score("Scoop", lookup)) == 42
```

在项目目录运行 `scoopy build`，然后将 `dist/` 中的 wheel 交给同平台用户。他们只需执行 `python -m pip install 路径.whl`。若要在隔离构建中使用未发布的工具包，可先在本仓库运行 `python -m pip wheel . -w /tmp/scoopy-tools`，再设置 `PIP_FIND_LINKS=/tmp/scoopy-tools`。

## 绑定已有库

在已有 `Cone.toml` 的目录中执行 `scoopy init --module acme_scores --export dev.acme.scores.add`。可以重复提供 `--export`。仅对普通库，省略名单会使用 `exports = "*"`，导出所有可见函数组。遇到不能自动映射的声明会报告原因。已有 `pyproject.toml` 时手动合并以下部分，保留项目的 `[project]` 元数据。

```toml
[build-system]
requires = ["hatchling>=1.27", "scoop-python"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
bypass-selection = true

[tool.hatch.build.targets.wheel.hooks.scoop]
module = "acme_scores"
exports = [
    "dev.acme.scores.add",
    "dev.acme.scores.score",
    { path = "dev.acme.scores.pick", name = "pick_long", parameters = ["Long"] },
]
```

普通 `library` 填写完整的公开导入路径。重载可按具体参数列表或 `scoopy inspect --json` 中的持久 `id` 选择。已有 `dynamic-library` 可以直接列出手写的 C 导出名，该模式只接受固定参数的标量接口。详细说明见[绑定与类型映射](https://github.com/scoop-lang/scoop-python/blob/main/docs/BINDINGS.md)。

## 项目命令

命令设计参考 [maturin 教程](https://www.maturin.rs/tutorial.html)，值类型选择参考 [PyO3 转换表](https://pyo3.rs/main/conversions/tables.html)。命令默认使用已安装的构建工具，添加 `--isolation` 可使用隔离构建环境。

| 命令 | 用途 |
| --- | --- |
| `scoopy new PATH` | 生成 library、打包配置、Scoop 测试和 Python 测试 |
| `scoopy init [PATH]` | 为已有 Cone 创建配置，保留已有源码，拒绝覆盖已有配置 |
| `scoopy inspect [PATH] [--json]` | 查看实际公开函数、重载、持久身份和不能自动转换的原因 |
| `scoopy generate [PATH] [-o DIR]` | 保留生成的 Scoop 消费项目、Python 模块、原生库和存根，供查看或调试 |
| `scoopy check [PATH]` | 构建临时 wheel 并在隔离的 Python 进程中验证导入 |
| `scoopy develop [PATH] [-i PYTHON]` | 将当前 wheel 装到虚拟环境或指定解释器 |
| `scoopy test [PATH]` | 运行项目的 Scoop 测试，在独立环境安装 wheel，执行 `python-tests/` 的 unittest 或导入检查 |
| `scoopy build [PATH] [-o DIR]` | 生成带平台标签的 wheel 和 `.pyi` |
| `scoopy sdist [PATH] [-o DIR]` | 通过 Hatchling 打包源码 |
| `scoopy publish [PATH] --dry-run` | 先生成 sdist，从该源码包构建 wheel，验证导入并列出两个文件。去掉 `--dry-run` 才会用 Twine 上传，需安装 `scoop-python[publish]` |

若项目有 `python-tests/requirements.txt`，`scoopy test` 会把其中的依赖和 wheel 一同装入临时测试环境。测试依赖不会写入 wheel 的运行时依赖。

Linux 的 `scoopy build` 默认生成本机 wheel。它会收集同目录的共享库，系统提供的库由安装环境负责。Scoop UI 项目推荐使用 Scoop 0.1.9 或更新版本和默认的 `scoopy build`，让 Python 和 Scoop 共用系统 GTK。运行环境需要 GTK ≥ 4.18、libadwaita ≥ 1.4 及兼容的图形库和 glibc。详见 [Linux 桌面部署](https://github.com/scoop-lang/scoop-python/blob/main/docs/WHEELS.md#linux-桌面部署)。

Linux 的 `scoopy build --manylinux auto` 和默认的 `scoopy publish` 使用 [auditwheel](https://pypi.org/project/auditwheel/) 生成 manylinux 标签，需在构建机上安装 `patchelf`。可用 `--manylinux manylinux_2_28_x86_64` 指定部署要求。系统符号版本过新时请在兼容的构建环境重新编译。

**依赖系统 GTK 的项目**请用 `scoopy publish --no-manylinux --dry-run` 检查源码包和本机 wheel。该选项跳过 auditwheel 修复，避免把第二套 GTK 和图形库装入 Python 进程。分发时选择接受本机 Linux wheel 的私有仓库。

## 可运行的例子

I/O 示例和 selector 探针使用 `scoop.asyncio 0.1.7` 的 `EventLoop.connectTcp` 默认方法。升级旧项目时删掉单独的 `import scoop.asyncio.connectTcp`。纯任务树和挂起回调只需 core 的协程支持。

```sh
scoopy test examples/values
scoopy test examples/io
scoopy test examples/python_io
scoopy check examples/calc
python -m unittest discover -s tests
```

- [基础类型、容器、重载和回调](https://github.com/scoop-lang/scoop-python/tree/main/examples/values/) 覆盖边界值、并发、嵌套、异常和双向取消。纯挂起调用由 Python 调度 Scoop 任务树。
- [原生 I/O](https://github.com/scoop-lang/scoop-python/tree/main/examples/io/) 通过 `context(loop: EventLoop)` 自动接入 Scoop 事件循环。Python 保持主循环，Scoop 负责原生定时器、DNS 和 TCP。需要支持 `add_reader` 的 Python 事件循环。
- [Python I/O](https://github.com/scoop-lang/scoop-python/tree/main/examples/python_io/) 由调用方的 asyncio 循环实现桌面 `EventLoop`。`scoopy test` 在标准 asyncio 和 uvloop 上分别运行计时器、DNS、TCP、UDP、文件、TTY 和 PTY 测试。
- [直接绑定 C 导出](https://github.com/scoop-lang/scoop-python/tree/main/examples/calc/) 和[监听 selector 的探针](https://github.com/scoop-lang/scoop-python/tree/main/examples/selector/) 展示已有动态库的打包方式。

### 用 Python asyncio 实现 Scoop EventLoop

普通库依赖 `scoop:scoop.asyncio` 0.1.7。要让它使用调用方的 Python 循环，在 `pyproject.toml` 已有的 `[tool.hatch.build.targets.wheel.hooks.scoop]` 下添加 `io = "python"`。Scoop 代码继续使用 `context(loop: EventLoop)`，Python 函数签名中省去这个参数。每次挂起调用都有独立的资源和取消作用域。详见[配置、接口对应关系和取消规则](https://github.com/scoop-lang/scoop-python/blob/main/docs/IO.md)。

执行 `scoopy develop examples/python_io` 后即可运行以下代码。

```python
import asyncio
import python_io

async def lookup(value):
    return value + 2

assert asyncio.run(python_io.delayed(40, 1, lookup)) == 42
```

使用 uvloop 时，安装并导入 `uvloop`，把入口换成 `uvloop.run(python_io.delayed(40, 1, lookup))` 即可。已有事件循环的应用直接 `await python_io.delayed(40, 1, lookup)`。两种循环共用同一个 wheel。

### 用 Scoop 驱动 Python async

使用默认的 `io = "native"` 时，带有 `EventLoop` 上下文的包还提供 [`run_with_scoop`](https://github.com/scoop-lang/scoop-python/blob/main/docs/SCOOP-HOST.md)。在尚未启动事件循环的线程调用它，Scoop 会负责阻塞等待。以下示例需要先执行 `scoopy develop examples/io`。

```python
import asyncio
import scoop_io

async def lookup(value):
    await asyncio.sleep(0.01)
    return value + 2

async def main():
    return await scoop_io.delayed(40, 1, lookup)

assert scoop_io.run_with_scoop(main) == 42
```

如果已有 Python 循环，直接在其中 `await main()`。两种方式都支持异步回调中再次调用 Scoop。

构建细节见[查询协议](https://github.com/scoop-lang/scoop-python/blob/main/docs/LSP-QUERY.md)、[wheel 与原生依赖](https://github.com/scoop-lang/scoop-python/blob/main/docs/WHEELS.md)和[异步生命周期](https://github.com/scoop-lang/scoop-python/blob/main/docs/ASYNC.md)。[验证记录](https://github.com/scoop-lang/scoop-python/blob/main/docs/PLAN.md)列出已覆盖的路径与限制。

## 发布 scoop-python

[CI](https://github.com/scoop-lang/scoop-python/actions/workflows/ci.yml) 在拉取请求和 `main` 更新时检查格式，从源码包构建通用 wheel，并在 Ubuntu 上用 Python 3.11、3.14 和 3.15 安装该 wheel 运行测试。CI 和 Release 均只使用 Linux。macOS 上可在本地执行上面的示例，并用 `scoopy develop examples/selector` 和 `python examples/selector/check.py` 验证 kqueue。

要演练发布，在 [Release](https://github.com/scoop-lang/scoop-python/actions/workflows/release.yml) 中选择 **Run workflow**，填写版本标签。手动运行只生成和测试产物。

正式发布时在要发布的提交上创建并推送新标签。标签决定包版本，支持 `vX.Y.Z` 和 `vX.Y.ZaN`、`vX.Y.ZbN`、`vX.Y.ZrcN` 预发布版。例如发布 0.1.0 时执行以下命令。

```sh
git tag -a v0.1.0 -m "scoop-python 0.1.0"
git push origin v0.1.0
```

标签触发的 Release 会复用 CI。全部测试通过后，独立的发布任务通过 [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/using-a-publisher/) 上传同一份源码包和 wheel。PyPI 绑定的仓库为 `scoop-lang/scoop-python`，工作流文件为 `release.yml`，环境为 `pypi`，无需设置 API Token。用户项目的 `scoopy publish` 命令使用各自的发布配置。
