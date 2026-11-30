# 子图隔离、三级作用域与多轮存档续接

定义主图与子模块之间的私有数据边界、持久化生命周期分层、中断恢复及同一存档的多轮问答续接协议。

## 1. 子模块私有输入输出边界

包装节点仅从 `DiagnosisState` 提取最小必需字段构造只读请求，子模块不接收或感知全量主图状态（定义见 `src/schemas/state/agents.py`）：

```text
DiagnosisState
  ├─ data_node   → DataRequest   → DataAgentState (fetch → analyze → summarize) → DataState
  ├─ vision_node → VisionRequest → VisionAgentState (逐图处理与观测归档)         → VisionState
  └─ manual_node → ManualRequest → ManualAgentState (rewrite → retrieve → review → supplement → finalize → synthesize) → ManualState
```

- `DataAgent` 与 `ManualAgent` 编译时指定 `checkpointer=None`，继承主图 `SqliteSaver` 快照并在单图内多次并发调用时按任务命名空间隔离。
- `VisionAgent` 为普通函数管道，按单图粒度写入业务证据归档并隔离单图异常；多轮会话新增照片时仅处理新图片并合并结果。

## 2. 三级存储作用域划分

| 作用域 | 存储载体 | 生命周期与承载内容 |
| :--- | :--- | :--- |
| **全局持久层** | `data/scada.db` (`scada_telemetry`, `diagnosis_artifacts`, `diagnosis_executions`) 与 Chroma `knowledge_base` | 跨任务永久保留：设备遥测、附 SHA-256 校验的原始采样/检索/视觉快照、阶段耗时与模型 Token 指标、每轮更新的 `final_state` |
| **任务线程层** | `PHM_CHECKPOINT_DB`（默认 `data/checkpoints.db`） | 按 `thread_id == trace_id` 同步持久化（`durability="sync"`）：保存多轮演进的阶段状态与 `artifact_id` 引用 |
| **单次调用层** | LangGraph `Runtime` 上下文与进程内存 | 单次执行有效：结构化合成回调等不可序列化运行参数，不进入 State 或数据库 |

## 3. 中断恢复与会话存档续接

- **框架中断（`GraphBubbleUp` / `interrupt`）**：逐层原样透传，`runner` 捕获中断后立即返回挂起快照，不提前归档 `final_state`。
- **同存档多轮续接（`run_followup`）**：在同一 `trace_id` 上同步已完成步骤 `checked_step_ids` 并提交新输入。纯文字追问复用已有 `data` 与 `reasoning` 实现快速回复；仅当传入新时间窗或追加现场照片时重置对应传感器/视觉模态及归因状态并刷新 `alert`。
- **纯 JSON 结构化存档**：`write_state_archive` 仅持久化完整 `.json` 状态档案（含可点击 `logic_chain` 绑定），系统不再自动生成 Markdown 诊断报告，正式诊断报告由工程师在人工复核后手写完成。

## 4. 编程与命令行入口

```python
from src.orchestrator.runner import run_diagnosis, run_followup, resume_diagnosis

first_state = run_diagnosis(initial_state, archive_path="data/frontend_jobs/archives/session.json")
next_state = run_followup(first_state, user_message="已完成 LOTO，下一步间隙标准是多少？", checked_step_ids=["step-1"])
resumed = resume_diagnosis(trace_id, resume_value=True, archive_path="data/frontend_jobs/archives/session.json")
```

```powershell
.venv/Scripts/python.exe main.py --inspect <TRACE_ID>
.venv/Scripts/python.exe main.py --resume <TRACE_ID> --archive-out data/frontend_jobs/archives/resumed.json
.venv/Scripts/python.exe main.py --resume <TRACE_ID> --approval true --archive-out data/frontend_jobs/archives/resumed.json
```
