# wheel 构建和动态库装载

目标是用户安装后可以在任意工作目录 `import acme_scores`。编译器、sysroot、构建期签名查询工具、libclang 和构建插件只在构建机上需要。首批以本机构建为准，每个 OS、架构和所承诺的最低系统版本分别出包。

## 同一个构建入口

- `scoopy build .` 调用 [PEP 517](https://peps.python.org/pep-0517/) 前端 `python -m build --wheel`。用户也可直接用该前端。Python 发行名、版本、最低 Python 版本和依赖取自 `[project]`，Scoop 的坐标和版本取自 `Cone.toml`。前者决定 pip 安装名，`module` 决定 import 名。
- `scoop-python` 构建工具包注册名为 `scoop` 的 [Hatchling 构建钩子](https://hatch.pypa.io/latest/plugins/build-hook/reference/)。隔离环境通过 `[build-system].requires` 安装插件及它的构建依赖。优先使用显式配置的 Scoop 驱动，否则查找 `scoop` 并检查动态库能力，继承用户的 `SCOOP_SYSROOT`。如果将来提供 `scoop python` 子命令，按驱动的外部命令安装机制分发并使用 `SCOOP_DRIVER`。普通 pip 安装命令不依赖该机制。
- `initialize` 运行[绑定生成](BINDINGS.md)，收集原生文件并检查平台。将完整包暂存在项目树外的临时目录，再设置 `build_data["force_include"]` 把它映射为 `acme_scores/`。设置 `pure_python = False` 和明确的 `tag`。项目中使用 `bypass-selection = true`，避免把尚未生成的包视作缺失输入。暂存目录不能放在项目树的 `stage/acme_scores`，否则后端可能按命名空间包重复收录。
- 由 [Hatchling wheel builder](https://hatch.pypa.io/latest/plugins/builder/wheel/) 生成发行元数据和文件记录。构建失败时不发布半成品。`finalize` 在后端完成读取后清理临时文件，失败时由构建进程收回临时目录。发行前的原生依赖修复工具如产生新 wheel，以修复并通过验收的文件为发布物。

## 包的内容

以 macOS arm64 为例，包名为 `acme_scores-0.1.0-py3-none-macosx_15_0_arm64.whl`。这里的最低系统版本来自探针产物，真实项目按所带库共同支持的版本填写。

```text
acme_scores/
    __init__.py
    __init__.pyi
    py.typed
    _loader.py
    _wire.py                   # ordinary library bindings
    _bridge.py                 # ordinary library bindings
    _host.py                   # native event loop bindings
    _native/
        libacme_scores.dylib
        libscoop_runtime.dylib
        ...                    # required shared libraries
acme_scores-0.1.0.dist-info/
    METADATA
    WHEEL
    RECORD
```

包内带 [类型存根与 py.typed](https://typing.python.org/en/latest/spec/distributing.html) 以及需要随附的许可文件。原生文件位于可解析的实际安装路径上，按 [wheel 规范](https://packaging.python.org/en/latest/specifications/binary-distribution-format/) 设置 `Root-Is-Purelib: false`，安装到 platlib。只使用 Python 标准库 ctypes 调用 C ABI 时，`none` 表示不依赖某个 CPython 扩展 ABI。平台标签仍必须匹配二进制，不能使用 `any`。将来若加入 CPython 原生扩展，按其实际 ABI 重新选择标签。

### 原生依赖

从动态库根和 Scoop runtime 出发，递归读取 Mach-O 加载命令或 ELF 的 `DT_NEEDED`，保留实际使用的 Scoop 动态依赖和允许随附的非系统依赖。`native_outputs` 不能当作完整部署清单。每个 runtime 和公共提供方只收一份，无法解析、名字冲突或架构混用时报告具体依赖链。`.slib`、`.h`、锁文件、源码和构建缓存不进入运行包。

| 目标 | 本地验证及发布限制 |
| --- | --- |
| macOS | 使用 `@loader_path` 等相对布局。逐个检查架构及最低系统版本，单架构产物用对应标签。可用 [delocate](https://github.com/matthew-brett/delocate) 收集和修复依赖，改写 Mach-O 后重新签名并验证。 |
| Linux GNU | 默认构建本机 `linux_aarch64` 或 `linux_x86_64` wheel，使用 `$ORIGIN` 解析同目录库。安装环境需要提供相应的系统动态库。`scoopy build --manylinux auto` 及默认的 `scoopy publish` 通过 [auditwheel](https://github.com/pypa/auditwheel) 检查和修复，按真实符号依赖生成标签。可显式传入目标策略，若当前系统库过新，需在较早的目标基线环境重新构建。 |

Linux 构建时静态读取 ELF。每个 `DT_NEEDED` 必须是文件名。优先收集输出目录里的同名文件，并递归检查它的依赖。引用同目录文件时，调用方需要 `$ORIGIN` 或 `${ORIGIN}`。不接受额外的 RPATH 或 RUNPATH，避免把构建机路径带进 wheel。

同目录没有匹配文件时，使用 auditwheel 读取的 glibc 默认目录和 `ld.so.conf` 配置，查找架构匹配的系统共享库。这些库由安装环境提供。仅在 `LD_LIBRARY_PATH` 或 `AUDITWHEEL_LD_LIBRARY_PATH` 中可见的库不能满足此检查。找不到时，错误会指出引用方和依赖名。以 Scoop UI 为例，使用 Scoop 0.1.9 构建后，wheel 可只包含 Python 绑定库和 Scoop runtime。目标系统需要安装兼容的 GTK 4、libadwaita 及相关桌面库。

[平台标签](https://packaging.python.org/en/latest/specifications/platform-compatibility-tags/) 是兼容性承诺。不得将依赖 glibc 2.38 的文件直接改标为更老的 manylinux 基线。按 [PEP 600](https://peps.python.org/pep-0600/) 处理包内非系统库的全局 SONAME 冲突，必要时同步修改文件名、SONAME、引用方和加载器实际查找的名字。再次从最终 wheel 安装验证。不要要求用户设置 `LD_LIBRARY_PATH` 或 `DYLD_LIBRARY_PATH`。

### Linux 桌面部署

对使用 Scoop UI 的 Python 程序，建议在要支持的最早系统上运行 `scoopy build`，将生成的本机 wheel 交给兼容的机器安装。Python 和 Scoop 应共享同一套系统 GTK 和 Pango。Scoop 0.1.9 的 [Linux 图形依赖](https://github.com/scoop-lang/scoop/blob/v0.1.9/scripts/README.md) 要求 GTK ≥ 4.18 和 libadwaita ≥ 1.4。运行时无需安装 Scoop SDK。

要从源码包验证这条路径，可运行以下命令。

```sh
scoopy publish . --no-manylinux --dry-run -o dist/native
```

`--no-manylinux` 保留从 sdist 构建的本机 wheel，照常检查导入。它仅用于 Linux 上的 `publish`，与 `--manylinux POLICY` 互斥。若要上传，可移除 `--dry-run` 并用 `--repository-url` 指定接受本机 wheel 的私有索引。

[auditwheel repair](https://pypi.org/project/auditwheel/) 会把部分外部依赖复制进 wheel 并改写引用。系统插件和显卡驱动仍可能加载宿主版本。在同一进程中混用两套 GIO、Pango 或 EGL 可能导致类型重复注册、窗口卡住或创建 GLES 上下文失败。仅验证导入无法覆盖这些路径。也不能直接排除 GTK 后宣称符合 [manylinux](https://peps.python.org/pep-0600/)。

`linux_x86_64` 和 `linux_aarch64` 标签不记录 GTK 或 glibc 的最低版本。构建时能在系统目录找到同名库，只说明该机有对应架构的文件。分发前还应在目标系统的独立环境里安装 wheel，实际导入模块并启动窗口。

| 现象 | 处理方法 |
| --- | --- |
| 导入时 `libm.so.6` 提示找不到 `GLIBC_2.43` | 检查 `getconf GNU_LIBC_VERSION`。在 glibc 版本较低且符合图形依赖要求的构建机上重建。 |
| 导入时提示 `undefined symbol: gdk_device_get_active_layout_index` | 目标机缺少 [GTK 4.18 引入的接口](https://docs.gtk.org/gdk4/method.Device.get_active_layout_index.html)。检查实际装载的 GTK 版本。 |

## import 做什么

首版每个发行包以一个动态库根为主。生成的加载器按模块文件位置计算原生库绝对路径。先加载包内共享 runtime，再通过其模块 API 打开根，最后绑定 Python 函数。装载发生在普通宿主线程，不在系统动态加载钩子内初始化。导入不创建 asyncio 循环。

1. 由 Python 导入机制负责同一模块的首次初始化。`_loader.Module` 用 `ctypes.CDLL` 打开包内 runtime 并保留引用。首版针对单解释器进程。
2. 按 `runtime/include/scoop_modules.h` 声明原型。`scoop_module_load(path, &handle)` 返回 0 时可使用新模块或复用已有模块。它负责启动或增量登记。禁止对同一条路径再调用 `scoop_library_init`。手写单库加载可直接使用后者，但其状态 1 不能证明另一独立根已经登记。
3. 用 `scoop_module_symbol(handle, c_name)` 查找该模块登记的 C 入口，按生成的 cdecl 原型创建 `ctypes.CFUNCTYPE`。找不到名字时中止发布 Python 接口。所有句柄和函数地址保留到进程退出，不支持卸载或热替换。
4. 文件缺失、系统装载失败或模块状态异常转成 `ImportError`，附发行名、库路径、失败入口、原生错误或状态。用户无需为初始化问题排查 Python 类型转换。

| 模块状态 | 含义 |
| --- | --- |
| 0 | 成功或复用 |
| 2 | 并发或重入装载，当前忙 |
| 3 | 初始化失败 |
| 4 | 路径或参数不合法 |
| 5 | 原生库打开失败 |
| 6 | 模块描述或共享 runtime 不兼容 |
| 7 | 提供方或类型身份冲突 |

## 多个 wheel 同时导入

相互调用或共享 Scoop 对象的多个库，先在构建时归并到一个发行包，同一运行时和公共依赖只带一份。跨包加载须让所有根实际解析到同一 runtime 和相同的公共提供方。即便版本号相同，两份私有拷贝也可能违反该约束。全局唯一 SONAME 解决原生名字冲突，不能替代共享同一个堆。

首版不保证两个独立自包含 wheel 能在同一进程组合。遇到 6 或 7 时明确失败，禁止静默另起 runtime 或跨堆传句柄。若以后需要单独发包，优先验证独立的共享 runtime 发行包以及公共依赖放置方式。跨进程使用优先在新进程内重新 import，避免继承已运行的异步会话。

Scoop 依据为 `docs/specs/SCOOP-IMPL-SPEC.md` 动态库发布约定、`docs/specs/SCOOP-RUNTIME-SPEC.md` §2.8 和 `runtime/include/scoop_modules.h`。
