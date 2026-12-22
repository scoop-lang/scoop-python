# 从 Scoop 声明到 Python 函数

工具的输入是项目的 `Cone.toml` 和 `pyproject.toml`，输出是可交给 [wheel 构建](WHEELS.md)的包目录。构建时按根 Cone 的 kind 选择读取方式。`exports` 是显式的公开名单，防止把新依赖和内部辅助入口意外变成 Python API。两条路径共用 Python 名称检查、类型映射、加载器、存根与打包逻辑。

## 普通 library

以 [README](../README.md) 的 `scores` 为例。

1. 在作者项目中执行 `scoop build . --release --emit-slib --message-format json`。从逐行 JSON 的 artifact 记录取实际产物、目标、根与依赖路径。按构建结果读取相应文件，包括 core，保留 Cone 身份和已选择的版本。收集诊断时同时处理驱动的标准错误输出。
2. 构建工具内附一个与 Scoop 产物格式匹配的 Rust 读取器。将拟生成的入口 Cone 作为消费者，原 library 作为直接依赖，连同传递依赖按依赖优先顺序交给 `scoop_slib::CompileDependencyClosure::read_hir`。通过 `hir_metadata()` 的 `public`、`foundation` 与 `identities` 读取跨 Cone 接口。从 `CallableDeclarationRecordV1` 的 `effects().execution()` 识别挂起函数，递归检查参数的函数类型、参数名、结果类型和可见性。只消费公开声明。工具链与读取器格式不匹配时给出双方版本和升级建议。
3. 用配置里的限定名选出根库的公开顶层声明，解析完成后按编译器的声明和类型身份处理。歧义时列出候选签名。Python 默认取最后一个名字，保留大小写。遇到关键字、重名、生成器保留名、重载、未具体化泛型、可变参数、接收者或需调用者提供的上下文参数，提示作者提供有明确名字和签名的简单包装函数。当选择提供 I/O 的模式时，生成的挂起入口可满足精确的 `context(loop: EventLoop)`，Python 端不增加参数。首版要求显式传全部普通实参，包括带默认值的参数。
4. 生成独立的 `dynamic-library` Cone，使用不同于原库的坐标。在 `[dependencies]` 中以精确版本和 `artifact` 路径引用原库。沿用原构建的 sysroot、目标和依赖选择，必要时通过驱动的产物搜索路径传入传递依赖。桥直接使用的库在生成项目中声明为直接依赖。根据签名和构建选项只引入所需的桥代码。
5. 执行 `scoop build <bridge> --release --link-mode dynamic --message-format json`。按产生的 `header` 和 `output` 确定 C 原型与加载路径。生成的 Scoop 代码仍由 Scoop 编译器做普通调用检查。桥内允许调用 `suspend`，跨 C 的入口均为普通同步函数。

不解析格式化的文档签名，不在 Python 中复写 `.slib` 解码器。现有源码生成器为已有声明填充实现，独立 Cone 可以生成新的顶层入口。读取器和编译器的 Rust 依赖都留在构建端。

## 已经有 dynamic-library

直接使用该根本次构建发布的头文件，公开名单填写 C 导出的名字。例如作者已有 `@Export(abi = "c", name = "demo_add")` 时使用以下配置。

```toml
[tool.hatch.build.targets.wheel.hooks.scoop]
cone = "."
module = "acme_native"
exports = ["demo_add"]
```

用 [libclang](https://clang.llvm.org/docs/LibClang.html) 按目标平台解析 C 头文件，读取函数声明、调用约定和固定布局。只选择根直接导出的具名 cdecl 函数，跳过初始化入口。`int32_t demo_add(int32_t arg0, int32_t arg1)` 生成 `def demo_add(arg0: int, arg1: int, /) -> int`。不把合成参数名承诺为 Python 关键字参数。先支持定宽标量和 void 结果。按值的简单 CLayout 记录在验证字段偏移、大小、对齐和实际调用后逐类开放。

只有普通 `@Export` 的 Scoop ABI 符号、函数指针、裸指针、需要消费的句柄和未知所有权的返回值都无法只凭头文件推导安全的 Python 接口。例如 `uint64_t` 可能代表 `GcHandle`。直接模式要求作者只选值语义的 C 导出并承诺异常在导出内处理。选择该模式时检查可得的类型元数据，拒绝已知的资源类型。需要错误翻译、资源管理或挂起函数时走普通库路径。禁止从原生符号名猜测签名。

## 一份声明生成三种代码

内部每个条目保存已解析声明、参数名与类型、执行方式、C 入口名、值转换和资源释放方式。用同一条目生成 Scoop 包装函数、Python 运行代码和 `.pyi`。例如普通库的存根是

```python
from collections.abc import Awaitable, Callable

def add(a: int, b: int) -> int: ...
async def twice(value: int) -> int: ...
async def score(name: str, lookup: Callable[[str], Awaitable[int]]) -> int: ...
```

| Scoop 声明 | Python API | 生成的私有 C 边界 |
| --- | --- | --- |
| `Unit` 结果 | `None` | 只有状态 |
| `Boolean` | `bool` | 明确 0 或 1 |
| 定宽整数，含 `Int`、`Long` | `int` | 按符号与位宽检查，越界抛 `OverflowError`，不做截断 |
| `Float`、`Double` | `float` | 分别按 32、64 位转换 |
| `String` | `str` | 严格 UTF-8 字节串和显式长度，允许内嵌零 |
| `Array<Byte>` | `bytes` | 按原始八位复制并传长度，空值和空数组有别 |
| 上述非空值的单层 `T?` | `T \| None` | 独立存在标志和载荷，拒绝嵌套可空类型 |
| `suspend (A) -> B` 参数 | `Callable[[A], Awaitable[B]]` | 作用于本次根调用的回调编号，逐次调用独立编号 |

首版挂起回调只作为挂起函数的参数，允许零个或多个可映射值参数和可映射结果。普通函数参数、任意 class、泛型容器和逃逸到根调用以后的 Python 回调没有隐式转换。逃逸后调用已关闭的包装函数应在 Scoop 内报告失效，不保留 Python 对象指针。未支持的类型在构建时精确报告到函数、参数或返回位置。

### 同步入口的所有权

例如 `add` 可生成如下私有 C 原型，真实名字带模块前缀。状态、结果、错误的访问规则也用于异步完成事件。

```c
#include <stdint.h>

typedef struct {
    int32_t kind;
    uint8_t *message;
    uint64_t length;
    uint64_t cause_id;
} SpError;

int32_t sp_add(int32_t a, int32_t b, int32_t *out, SpError *error);
void sp_free(void *buffer);
```

- `SpError` 对应带 `@Export` 和 `@CLayout` 的桥记录，结构和可选错误编号的表示由两端共同生成。
- Python 在调用前设置 `argtypes` 和 `restype`。输入借到同步入口返回。异步入口在提交成功前把文本和字节复制到受管对象，不能把临时的 Python 地址留给后续任务。
- 成功只读 `out`。桥在 Scoop 侧捕获可恢复的 `Throwable`，失败返回非零状态和含种类、消息及可选回调错误编号的 `SpError`。Python 将业务异常转换为包内 `ScoopError`，保留原始信息。进程级终止无法转换为 Python 异常。
- 返回的变长数据由分配它的模块发布地址和长度，Python 复制后在 `finally` 中调用该模块的释放入口。放弃、取消和解码失败也必须释放一次。跨语言栈不允许异常展开。
- 受管对象只存在于 Scoop 侧的强引用表。确实需要把单次所有权交出时使用 `getGcHandle`，接收方只消费一次 `releaseGcHandle`。可重复调用的会话编号和回调编号不能当作 GC 句柄或对象地址。

挂起函数生成 `sp_start_<name>`，同步返回是否成功提交。完成、取消和回调协议见[双向异步](ASYNC.md)。这些私有入口随同一 wheel 一起更新。

依据为 Scoop 仓库的 `docs/specs/SCOOP-SPEC.md` §11.9、§13，`compiler/slib/src/compile_dependencies.rs` 和 `compiler/hir/src/cross_cone_interface/`。源码版本和验证范围见[实施与验收](PLAN.md)。
