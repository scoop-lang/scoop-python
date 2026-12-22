# 用 Scoop 语言服务生成普通库绑定

`scoopy` 使用 [Scoop 0.1.8 的公开函数查询](https://github.com/scoop-lang/scoop/pull/431)。查询侧负责解析对消费方可见的函数、重载及类型。Python 侧决定如何绑定它们。

## 从普通库到 wheel

1. [构建器](../src/scoop_python/project.py) 读取 `scoop build --emit-slib --release --message-format json` 的 artifact 记录。临时 dynamic-library 以该路径和精确版本直接引用原库。传递依赖沿用记录中的目标和产物。
2. 在消费方的 `src/bridge.scoop` 写入包声明。按指定公开路径批量查询。省略路径即可枚举该提供方的公开函数，供 `scoopy inspect` 与 `exports = "*"` 使用。
3. [声明选择](../src/scoop_python/model.py) 按配置选定重载，检查参数和返回类型。[生成器](../src/scoop_python/generate.py) 使用相同的类型信息生成消费方调用、Python 函数和存根。
4. 在同一消费项目编译动态库，检查 C 导出并[打包](WHEELS.md)。最终由 Scoop 编译器检查真实导入和调用。

等价查询示例需要先准备好消费项目及其依赖。

```sh
scoop-lsp query exports glue/src/bridge.scoop --project glue --purpose production \
  --target aarch64-apple-darwin --provider dev.acme:scores:0.1.0 \
  --name dev.acme.scores.add --name dev.acme.scores.score --format json
```

CLI 使用外层 schema 2。只接受 ok 或 empty。无匹配项的路径对应空候选数组，项目加载失败和部分结果会中止构建。`scoopy inspect --json` 直接输出内层 schema 1。每个 item 按路径返回一组候选，可以从中复制 `id`。同一个路径可以重复选择多个重载，需分别指定 Python 名。

## LSP 缺口清单

原先的 hover 和 signature help 使用展示字符串，可能省去外层挂起标记。以下需求已在 [scoop/exports 及其 CLI](https://github.com/scoop-lang/scoop/blob/4766b314b/docs/language-service/CLI.md#公开函数与重载) 中实现。

| 需求 | 查询提供的数据或行为 |
| --- | --- |
| 直接依赖的批量解析 | 消费方、提供方、实际目标、按原顺序返回的公开路径和重载组 |
| 函数和递归类型 | 标称类型的声明身份与来源、类型参数、元组、展开后的别名、每层独立的 suspend 标记 |
| 调用约束 | 归属、接收者、上下文、泛型、默认参数、变长参数、安全性和 Release 调用约束 |
| 诊断及版本 | 能力声明、结果版本、逐路径空结果和项目诊断 |
| 公开路径与声明来源 | 重导出路线、原始声明方和可用的源码位置，无源码附件也能读签名 |
| 枚举 | 支持源码依赖和 .slib，按提供方枚举或按包筛选 |

例如 `suspend fun score(name: String, lookup: suspend (String) -> Int): Int` 生成以下 Python 类型存根。外层挂起决定 Python 函数的形式，内层挂起决定回调是否返回可等待对象。

```python
from collections.abc import Awaitable, Callable

async def score(name: str, lookup: Callable[[str], Awaitable[int]]) -> int: ...
```

可用 `scoopy inspect examples/values` 查看真实签名。尚需显式包装的类型和调用形式列在[绑定规则](BINDINGS.md)中。查询能描述的声明范围大于现有自动映射范围。
