# 日志：当前实现

代码入口为 `src/core/logger.py`，核实日期 2026-11-17。

## 记录方式

业务模块使用 get_logger(__name__) 和 logger.info / warning / exception。
入口 run_diagnosis → invoke_graph → build_graph_config 注入 trace_id、thread_id、log_graph_name。
日志在写入时尝试读取 LangGraph 当前配置中的 node、step、checkpoint namespace，
并从可用的 runtime.execution_info 读取执行信息；取不到时回退入口上下文或占位值。

```python
from src.core.logger import get_logger
logger = get_logger(__name__)
logger.info("开始时序分析")
```

setup_logging 在进程内初始化一次：QueueHandler + QueueListener，控制台输出和
logs/app.log 文件输出。文件以 10 MiB 轮转、保留 5 份备份，退出时停止队列监听。
路径锚定项目根；日志格式器保留完整 trace/thread，控制台使用短标识和层级展示。

## 实际范围

- 入口及主图节点已有 logger；节点开始、完成、错误等信息由业务代码显式记录。
- 框架 namespace 用于辅助展示，当前 data 子图采用函数内 invoke；不能保证所有内部层级
  都显示为完整的 diagnosis/data/analyze 路径。
- Data、Vision 和独立 RAG 仍有 print 输出，不自动带上述上下文。
- 阶段和模型调用指标另存业务 SQLite 的 diagnosis_executions：含耗时、模型标识、Prompt 哈希和 Token 用量；不等于完整 Span 系统或费用结算。
- trace_id 由调用方提供，runner 不创建新的任务 ID，只检查一致性。

本次演示运行输出还可查看 logs/sqlite_deepseek_run.log（本地忽略文件）。
测试为 tests/test_logging_context.py；它验证框架节点上下文读取，不代表所有模型调用都已被观测。

主图同步保存 checkpoint；日志上下文、阶段审计和模型调用记录关联同一 trace_id。详见 [State 流转约定](state_flow.md)。
