# Scoop 驱动 Python async

目标是一个线程上只由 Scoop 等待系统事件。Python 继续执行自己的 Task、Future、异常传播和 ContextVar。已经运行的 asyncio 主循环只需[反向等待 Python 回调](ASYNC.md)时，不必转移主循环。

## 用户入口

拟在 `io = "native"` 的包中提供一个显式同步入口。它与普通 `await scores.score(...)` 的分工不同。

```python
import asyncio

import acme_scores as scores


async def main() -> int:
    await asyncio.sleep(0.01)
    return await scores.twice(21)


assert scores.run_with_scoop(main) == 42
```

- Python 已启动时，由同步调用进入 `sp_host_run`，在调用线程执行 `eventLoop().run`。`ctypes.CDLL` 在执行 Scoop 时释放 GIL。每次推进 Python 使用保持强引用的 `CFUNCTYPE` 回调，在该线程取得 GIL，返回后交还控制权。所有异常在进入原生边界前保存，返回同步调用者时再抛出。
- 若线程已有运行中的 Python 循环，同步入口直接报错并指出应使用通常的 `await`。Scoop 已有运行中的单线程 `PlatformEventLoop` 和 Job 时，另一个接入点是在其 owner 线程的作用域内挂起等待 Python，直接使用现有执行器，不嵌套调用 `run`。首批不将可迁移的多 worker 执行器用作 Python 主循环。
- 独立 Scoop 程序做进程入口时另需嵌入 CPython、配置模块查找路径和解释器寿命。它可以复用下述调度机制，属于独立交付物。普通 wheel 不链接特定版本的 libpython，也不终止调用方的解释器。

### 进程从 Scoop 启动时

独立程序使用一个小型 C 嵌入层。Scoop 在原生循环的作用域里按模块名和函数名提交调用，例如 `guest.call("scores", "lookup", name)`。这是拟议调用形式，结果类型和参数仍由生成的绑定描述。宿主加载 Python 函数，将其返回的 awaitable 放入专属循环，Scoop 调用者挂起。结束时按同一套成功、异常和取消协议恢复等待者。

嵌入层按 [CPython 初始化配置](https://docs.python.org/3/c-api/init_config.html) 选择解释器和模块路径。每次进入 Python 时按其[线程状态规则](https://docs.python.org/3/c-api/threads.html)关联解释器线程状态，等待 Scoop I/O 时释放 GIL。Python 对象只在该层持有和释放。由程序创建的解释器在全部客体任务和回调退出后由程序收尾。这个场景需要匹配的 CPython 开发与运行库，独立于普通 wheel 的安装契约。

## 将控制权交还给 Scoop

创建一个专属 `asyncio.SelectorEventLoop`，传入自己创建并保留引用的 `selectors.DefaultSelector`。先建立 Python 根任务。Python 只在 owner 线程上进入如下的单步函数。

```python
def step(loop):
    loop.stop()
    loop.run_forever()
```

[asyncio 对 run_forever 的公开约定](https://docs.python.org/3/library/asyncio-eventloop.html#asyncio.loop.run_forever)允许提前 stop。这样会以零超时查询 selector，执行一批就绪回调并返回。回调中新安排的工作留到后续轮次。Python 代码在每个执行片段内都能使用 `get_running_loop()`。不需要读写 `_ready`、`_scheduled`、调用 `_run_once` 或手动对协程做 `send`。

Scoop 作用域中的宿主协程掌握每次进入 Python 的时机。整个会话最多有一次推进在执行。下面是调度伪代码。

```text
while guest still needs work:
    run one nonblocking Python step
    deliver requests for Scoop from that step
    if guest is finished:
        begin or advance shutdown
    else if guest has immediate work:
        yieldCoroutine()
    else:
        suspend until native reply, external wake, selector readiness or nearest timer
```

等待必须能被其他事件打断。例如 Python 有一个十秒的计时器，同时 Scoop 在一毫秒后完成请求，宿主应立即恢复 Python。让每一轮等待只有一个获胜通知，发布前到达的通知锁存在会话里。恢复时撤销该轮的其他等待并确认收尾。空闲时没有固定频率的 tick。

### 就绪与定时器

- 在所支持的 SelectorEventLoop 子类中，通过公开 `call_soon` 和 `call_soon_threadsafe` 在成功登记后请求下一轮。前者在当前批次内只记标志。后者还要唤醒正在等待的宿主，不能依赖一个恰好到时的定时器。阶段一可从线程安全的普通 C 入口完成一个 Scoop continuation。
- 定时器走公开 `call_at`、`call_later`，由原实现创建和执行 `TimerHandle`。桥按 `when()` 记录最近截止时间，重复经两种方法进入时只记一次。跳过 `cancelled()` 的句柄。只淘汰已被一次覆盖该截止时间的 Python 步骤处理过的记录。若时间在本轮执行期间刚到，先请求下一轮以免漏报。
- 以 `loop.time()` 计算相对时长，跨时钟传差值。由宿主协程在活动 Job 下调用 `EventLoop.schedule`。计时器回调只通知宿主，宿主重新读取时钟，Python 自己选择到期回调。提前撤销可能导致一次多余唤醒，但不能重复执行回调。
- 仅通过公开接口能否观察到所有需继续推进的工作要逐版验证，特别是 Task 工厂、跨线程提交、异步生成器、异常处理器和执行器完成。首批只承诺经过验证的标准库循环，第三方循环与 Python 信号、子进程能力单独测试。

## I/O 只监听一个聚合描述符

macOS 的 [KqueueSelector](https://docs.python.org/3/library/selectors.html#selectors.KqueueSelector) 和 Linux 的 [EpollSelector](https://docs.python.org/3/library/selectors.html#selectors.EpollSelector) 公开 `fileno()`。先让 Python 保留 socket、管道、读写兴趣及内部唤醒通道，再由 Scoop 等待这个聚合描述符**可读**。可读时回到上面的 step，具体是哪个 socket 可读或可写仍由 Python 查询。桥不需要逐个截获 `add_reader` 和 `add_writer`。

```text
Python sockets / cross-thread wake
                ↓
       Python kqueue / epoll
                ↓  one borrowed descriptor
       Scoop native event loop   ←   Scoop timers / other Jobs
                ↓
           step(asyncio)
```

拟使用 [PlatformEventLoop.waitReadable(fd)](WAIT-READABLE.md)。空闲时单独启动一个等待 fd 的子任务，最近的 Python 计时器到期就取消这个子任务。无论谁先到，等该轮作用域退出、后端不再使用借来的 fd 后再推进 Python。一次通知可能已经失效，允许空步骤，随后重新等待即可。

[原生后端实测](WAIT-READABLE.md#原生后端实测) 已验证 Dispatch 和 io_uring 都能直接等待对应的聚合 fd。macOS 上读空后重新监听可能多唤醒一次。即使本轮查询没有事件，也照常返回宿主并重新判断是否等待。现有 `EventLoopHost.watch` 让宿主监听 Scoop，方向相反。

如果目标后端无法可靠监听聚合描述符，再评估实现 [`selectors.BaseSelector`](https://docs.python.org/3/library/selectors.html#selectors.BaseSelector)。此时将 `register/modify/unregister` 的读写兴趣交给 Scoop，`select(0)` 只交付收集好的就绪事件。需要处理错误和挂断、同步撤销、fd 复用与迟到事件，成本更高。缺少监听能力的早期阶段只承诺 Python 就绪工作、计时器及显式的 Scoop I/O 代理，不宣称普通 asyncio 网络库已兼容。

## 双向调用和退出

Python 在一步里调用 `await scores.twice(...)` 时，生成的函数识别当前宿主会话，登记请求并返回等待 Future。退出本轮后由现有 Scoop 作用域启动子任务。任务沿用原生 EventLoop，不能再创建一个由 Python 驱动的 EventLoop。完成后把结果排给 Python 下一轮。Scoop 等待 Python 函数时使用同一个客体循环，沿用[回调、错误与取消协议](ASYNC.md)。等待期间不持锁，不在 Python 回调栈中递归进入 step。

Python 根结束或外层 Scoop Job 取消时，先停止新请求，再取消并等待剩余 Python Task 和双方在途调用。必要的退出步骤在受保护的清理作用域内继续推进。依次等待 `shutdown_asyncgens()` 和 `shutdown_default_executor()`，确认描述符监听与计时器已撤销，关闭 Python 客体循环，释放回调，最后让 Scoop 的作用域返回。只有创建循环的一方可以关闭它。
