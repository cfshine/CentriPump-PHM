# 日志与执行观测

说明 `src/core/logger.py` 的异步日志管道与 `src/utils/execution_store.py` 阶段审计表的职责边界。

## 1. 运行时上下文自动提取

业务模块统一通过 `get_logger(__name__)` 获取日志器，无需包装节点函数或手动拼接 `trace_id`：

```python
from src.core.logger import get_logger

logger = get_logger(__name__)
logger.info("时序分析完成")
```

- 图内执行时，过滤器自动从 `langgraph.config.get_config()` 与 `langgraph.runtime.get_runtime()` 提取 `trace_id`、`thread_id`、`node`、`step`、`node_attempt` 与层级路径 `graph_path`。
- 图外入口调用通过 `log_context(...)`（基于 `ContextVar`，线程与协程安全）关联同一 `trace_id`。

## 2. 输出通道与审计分工

| 通道 | 位置与机制 | 记录内容 |
| :--- | :--- | :--- |
| **控制台输出** | `QueueHandler` + `QueueListener` 异步写入 `stdout` | 时间戳、着色级别、图节点路径、12 位短 `trace_id` 与消息正文 |
| **滚动日志文件** | `logs/app.log`（单文件上限 `10 MiB`，保留 `5` 份备份） | 完整 `trace_id`、`thread_id`、`run_id`、`step`、`attempt` 及格式化异常栈 |
| **运维审计表** | `data/frontend_jobs/ops.db` 表 `audit_logs` | 服务启停、鉴权成功/失败、终端强踢、密钥轮换、SCADA 告警跃迁、报警签收/消除、台账登记与诊断任务完成/失败 |
| **阶段与模型审计表** | `data/scada.db` 表 `diagnosis_executions` | 每次节点/子阶段尝试的起止状态、耗时毫秒数、模型名称、Prompt SHA-256 与公开 Token 用量 |

验证命令：`.venv/Scripts/python.exe -m pytest tests/test_logging_context.py -q`。
