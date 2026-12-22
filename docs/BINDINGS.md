# 从 Scoop 声明到 Python 函数

## 普通 library

[项目构建](../src/scoop_python/project.py) 从 `scoop build --release --emit-slib --message-format json` 读取实际目标、根坐标、产物和传递依赖。它在临时目录创建消费方 dynamic-library，通过精确版本和产物路径引用根，使用 `--cone-path` 指向此次构建的依赖。查询与编译使用同一个项目和目标。

[声明选择](../src/scoop_python/model.py) 根据[公开函数查询](LSP-QUERY.md)解析导出项。字符串使用最后一段作为 Python 名。对象形式的 `path` 指定完整路径，`name` 可以改名，`parameters` 选择展开别名后的具体参数类型，`id` 可指定单一持久声明身份。重复导入同一路径时复用一个 Scoop 别名。

[生成器](../src/scoop_python/generate.py) 为每个选择生成带静态参数和结果类型的 Scoop 调用、同名 Python 函数和 `.pyi`。编译器检查实际调用。构建钩子用 libclang 核对两个桥接入口和回调的 C 原型，再[打包原生依赖](WHEELS.md)。

运行 `scoopy generate examples/values -o build/values` 可保留与构建 wheel 使用的同一套生成结果。目标目录须为空。`build/values/cone/src` 包含生成的 Scoop 入口和选中的模板，`build/values/python/scoop_values` 是可导入的完整包。消费项目引用本机的精确产物路径，适合排查编译错误。已有 dynamic-library 只产生 Python 包。

```sh
PYTHONPATH=build/values/python python -c 'import scoop_values as api; print(api.add(41))'
```

## 值映射

| Scoop | Python | 约定 |
| --- | --- | --- |
| Unit | None | 无载荷 |
| Boolean | bool | 与整数区分 |
| Int8、Int16、Int、Long 及对应无符号类型 | int | 按 8、16、32、64 位校验符号和范围，越界抛 OverflowError |
| Float、Double | float | 分别按 32 位与 64 位浮点位模式传输 |
| Char、String | str | 一个 Unicode 标量或严格 UTF-8 字符串，支持内嵌零 |
| Array&lt;Byte&gt;、Array&lt;UInt8&gt; | bytes | 也可传入 bytearray 和 memoryview |
| MutableArray 的上述字节类型 | bytearray | 复制返回，原对象不变 |
| 其他 Array、MutableArray、ArrayList、List、MutableList、Collection | list | 元素递归转换，接受普通序列 |
| ArrayDeque | collections.deque | 保留两端顺序，接受普通序列或 deque，结果为新队列 |
| Map、MutableMap、HashMap、LinkedHashMap | dict | 接受 Mapping，键为标量 |
| Set、MutableSet、HashSet、LinkedHashSet | set | 可传入 frozenset，元素为标量 |
| 元组 | tuple | 长度与各位置类型固定 |
| T?、Option&lt;T&gt; | T 或 None | 显式存在标记，拒绝重复可空和 Unit? |
| 普通函数参数 | Callable | 当场回复，拒绝误传协程 |
| 挂起函数参数 | Callable 返回 Awaitable | 仅挂起入口，支持多个并发挂起点和嵌套调用 |

传递集合采用值语义。一个调用的输入、回调参数、回调结果、最终值和错误均使用同一转换器。共享引用、环状对象图和任意类没有隐式身份映射。基础类型按声明来源识别，用户自定义的同名类型不会自动变成内置类型。

保留参数名。遇到 Python 关键字时追加下划线，例如 `from` 对应 `from_`。可以省略末尾连续的默认参数，默认表达式由 Scoop 执行。重载组内始终显式传入默认参数，避免省略值后解析到另一个重载。末尾默认空数组的 vararg 使用 Python 的 `*args`，字节变参也逐项按整数范围检查。需要显式包装的情况包括泛型函数、接收者、任意上下文、unsafe、原生指针、作为结果的函数或不能唯一确定的重载。唯一自动提供的上下文是挂起函数的单个 `scoop.asyncio.EventLoop`。

## 私有调用边界

`scoopy_start` 接收函数编号、带长度的输入和两种函数指针。标量使用小端字，字符串和字节数组由字节数与原始字节组成，其他集合按个数传元素，元组按声明顺序传值。Scoop 在入口复制输入。Python 必须在回调返回前复制借用的数据。

每个工作项或回调请求携带一个 `GcHandle<Ticket>`。通过 `scoopy_resume` 消费一次，取消通知只引用原请求。Scoop 业务异常通过完成通道传递。Python 回调失败时原异常留在本次调用内，Scoop 收到可捕获的错误。若错误传回 Python 则恢复同一异常对象。参见[生命周期](ASYNC.md)。

## 已经有 dynamic-library

[直接绑定](../src/scoop_python/bindings.py) 用 libclang 读取根库的头文件，名单填写显式 C 名，例如 `exports = ["add", "invert"]`。只支持固定 cdecl 标量参数以及标量或 void 结果。参数使用位置形式。作者负责在 C 导出内处理异常，且仅选择值语义的导出。原生资源和句柄不能靠 C 整数声明推断所有权。
