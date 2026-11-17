# State 流转与持久化约定（schema 2.2）

2026-11-17 更新。目录结构保持不变；子图数据传递使用私有 State，运行快照继承主图。

## 1. 边界

```text
DiagnosisState
  → data_node 提取 DataRequest
    → DataAgentState: fetch → analyze → summarize
    → DataAgentOutput.data → 主图 data
  → vision_node 提取 VisionRequest
    → VisionAgentState: 逐图处理和观测归档
    → VisionState → 主图 vision
  → manual_node 提取查询、证据摘要、运行模式和任务身份
    → ManualAgentState: rewrite → retrieve → review → supplement → finalize → synthesize
    → ManualState → 主图 manual，摘要/降级 → workflow
```

私有模型在 src/schemas/state/agents.py；包装节点只发送声明的字段，子模块不再接收全量 DiagnosisState。
DataRequest 校验并规范 UTC 时间窗口；各 Request 禁止字段重赋值，Vision 图片引用额外深拷贝。
输入/内部/输出契约分离；临时回调放在 LangGraph Runtime context，不写 State 或 checkpoint。
节点返回仍使用白名单和真实 serde 往返校验，新增 request 写权限仅属于子图首节点。

## 2. Checkpoint 配置

- 主图在进程启动时复用 SqliteSaver，不为每次子调用创建独立 Saver。
- 两个 LangGraph 子图均 compile(checkpointer=None)，按次隔离并继承主图持久化。
- 主入口 invoke/ainvoke 使用 durability="sync"，下一步开始前等待当前快照写入。
- thread_id 由入口统一设置；不把 checkpoint 对象或 checkpoint_ns 当作业务输入。
- 子调用的业务 invocation_id 从框架任务 namespace 派生，独立调用使用新身份；同一恢复任务保持身份。
- Vision 当前为私有输入的普通流水线，有逐图业务归档，不是具备逐图恢复边界的 LangGraph 子图。

快照记录阶段间状态。一次调用中途在节点内部崩溃，尚未完成的当前节点仍可能重做；不承诺工具或模型调用严格一次。
每次正常新调用的子图从新状态开始；恢复未完成调用则继续该调用的已保存阶段。

## 3. 中间信息放在哪里

| 保存位置 | 实际内容 |
|---|---|
| 主图 State | 诊断输入、最终分析证据、提议、门禁裁决、重要降级和证据引用 |
| Data 子图快照 | 精简 request、原始采样 artifact 引用、点数、统计结果和语义状态 |
| RAG 子图快照 | 精简 request、重写结果、检索 artifact 引用、审阅、补查状态、生成结果 |
| diagnosis_artifacts（业务 SQLite） | 原始采样 JSON、完整检索片段与分数、逐图结构化观测、查询和最终状态归档 |
| diagnosis_executions（业务 SQLite） | 每次阶段/模型尝试的身份、状态、耗时、错误类型、模型标识、Prompt SHA-256 和用量 |

中间原始时序、完整 Document、图片字节和 SDK 消息不放入子图 checkpoint。
图片本体仍使用文件/URI；观测结果独立归档。模型记录只保留公开指标，不保存密钥、原始消息或隐藏思维。

artifact 为不可变内容记录，附 SHA-256，读取校验内容和可选 trace 身份；不同内容产生不同引用。
DataState.telemetry_ref.artifact_id、ManualState.retrieval_artifact_id、VisionState.artifact_ids
给出结果对应的原始证据。Reporter 把这些引用加入溯源链。

阶段记录从 RUNNING 进入 SUCCEEDED / FAILED / DEGRADED / SKIPPED / INTERRUPTED / ABORTED。
跳过重写、无需审阅和无需补查都有明确 SKIPPED 记录。硬进程终止可能留下 RUNNING，不能解释为成功。
下一次尝试另存记录，不覆盖原始失败/中断尝试。

## 4. 失败与恢复

- Data 模型描述失败：保留统计，semantic_status=FAILED；主图记录 data_summary 降级。
- RAG 检索失败：FAILED；无相关片段：NO_HIT；均将 generation_status 置为 SKIPPED。
- 规程提炼失败：保留召回证据，generation_status=FAILED，不伪装成关键词成功。
- 框架 GraphBubbleUp/interrupt 信号逐层透传，不转换成普通 FAILED。
- runner 收到 interrupt 立即返回待恢复结果，暂不归档为最终状态、不生成最终报告。
- 业务失败若已被规则转换为最终裁决，则本次诊断已经结束；重试应创建新的初始任务，不能把它当作挂起恢复。

```python
from src.orchestrator.runner import run_diagnosis, resume_diagnosis

# 正常执行
result = run_diagnosis(initial_state, report_path="docs/report.md")
# 恢复未完成的异常步骤（原 thread）
result = resume_diagnosis(trace_id, report_path="docs/report.md")
# 恢复 interrupt，传审批结果
result = resume_diagnosis(trace_id, resume_value=True, report_path="docs/report.md")
```

CLI（在项目根执行；PHM_CHECKPOINT_DB 须指向原任务的 checkpoint 库）：

```powershell
.venv/Scripts/python.exe main.py --inspect TASK_TRACE_ID
.venv/Scripts/python.exe main.py --resume TASK_TRACE_ID --report docs/report.md
.venv/Scripts/python.exe main.py --resume TASK_TRACE_ID --approval true --report docs/report.md
```

最终状态独立归档为 final_state artifact，因此清理工作流 checkpoint 不会删除正式证据。
这不意味着可以删除业务 SQLite；恢复引用和审计仍依赖它。

## 5. 已验证

- 数据子图统计后中断，关闭连接并重建主图后恢复：取数和统计各执行一次，只有未完成描述节点重入。
- RAG 生成前中断，重建后恢复：重写/审阅不重复，首检索与补查各一次。
- 同一 Data 子图在同一父节点并发多次调用，结果和业务调用身份隔离。
- 清理测试 checkpoint 后，原始证据仍能从业务表读取。
- 主图中断时没有 final_state 归档，恢复完成后才归档。
- Vision 收到最小输入，私有图片引用修改不影响主图。
- 正常全流程 53 项测试通过，包括 LANGGRAPH_STRICT_MSGPACK=true。
- 真实 SQLite + RAG + 热像图 + DeepSeek 案例通过，6 次模型调用、阶段事件和最终归档可核对。

最新 [完整报告](state_flow_report.md)、[完整 State](state_flow_report.json)、
[阶段和模型调用记录导出](state_flow_audit.json) 与 [本地离线报告](state_flow_local_report.md)。
