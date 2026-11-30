# 主图拓扑与公共 State 契约

定义连续排障主图拓扑、十个顶层 `DiagnosisState`（Schema `5.0`）区域的写权限边界，以及逻辑链隐藏绑定与真实证据白名单防伪约束。子图内部状态与恢复协议见 [state_flow.md](state_flow.md)。

## 1. 主图拓扑与写权限白名单

```text
START → start_node → engineer_text / data / vision（三路并行）
      → evidence_merge → manual（纯检索：改写 + CUDA 召回重排 + 按需补查，直传 Top-4 原文）
      ├─ [有可用时序 OK/PARTIAL 或视觉缺陷 DEFECT_FOUND] → reasoner → safety_notice
      └─ [纯规程问答/无关图短链] ────────────────────────→ safety_notice
      → assistant_reply → rule_reviewer → archiver → END
```

所有主图节点受 `@node_output` 装饰器约束，仅允许返回自身归属的顶层键，并在返回时执行 Checkpoint 序列化往返校验：

| 节点 | 核心职责 | 允许写入区域 |
| :--- | :--- | :--- |
| `start_node` | 校验非空 `trace_id`/`device_id`；规范化时间窗，双端皆空时保持空字符串以支持纯问答 | `context` |
| `engineer_text` | 确定性切分本轮输入原样子句与诉求列表（零大模型调用）；无文本记 `EMPTY` | `engineer_text` |
| `data` | 委派 `DataAgent` 子图完成遥测拉取、分段统计、DE/NDE 规则判定与纯确定性现象模板汇总（零大模型调用）；无窗口跳过 | `data` |
| `vision` | 有现场图时逐张执行 OCR 评估与视觉缺陷识别；多轮补传图片时增量合并前序结果（遇 401/402/网络等致命 API 故障立即熔断） | `vision` |
| `evidence_merge` | 并行汇合点：收集本轮可用模态来源、去噪精简摘要、真实证据引用白名单与当前降级步骤 | `workflow` |
| `manual` | 构造纯净自然语言查询并注入前序对话 `history` 消解指代；委派 `ManualAgent` 子图执行查询改写、CUDA 召回重排与按需补查（明显跨界低余弦输入自动跳过审阅补查），精选 Top-4 原文片段直传下游 | `manual`, `workflow` |
| `reasoner` | 在有实测数据或视觉缺陷时由 `route_after_manual` 路由进入（多轮口头补充新现场现象时自动重评）；读入全资料 `source_id` 与 Top-4 规程原文一次完成多假设归因参考提议 | `reasoning`, `workflow` |
| `safety_notice` | 非模型化确定性硬性安全提醒引擎（`rules/safety_notice.py`），生成通知等级与红色弹窗内容 | `alert` |
| `assistant_reply` | 读取已预标精确 `source_id` 的各类上游资料，单轮调用 `SubmitAnalysisListTool` 一次性注入完整情况分析逻辑链与可勾选 `repair_steps` | `session`, `workflow` |
| `rule_reviewer` | 纯确定性格式完整性护栏（零大模型调用）：校验答复非空、逻辑链拓扑、绑定引用与内部 `source_id` 泄漏情况 | `session`, `alert`, `workflow` |
| `archiver` | 汇总全链路去重证据链与 SHA-256 存档指纹，只写结构化存档元数据而不生成文本报告 | `archive` |

## 2. 十个顶层 State 区域契约

所有模型继承 `StateModel`（`extra="forbid"`），Schema 版本为 `5.0`：

| 区域 | 核心字段与边界 |
| :--- | :--- |
| `context` | `trace_id`, `device_id`, `start_time`, `end_time`, `alarm_code`, `user_query`, `image_refs`, `telemetry_uri` |
| `engineer_text` | `status` (`PENDING`/`EMPTY`/`RECORDED`/`FAILED`), `text`, `summary`, `observations`, `requests`, `error` |
| `data` | `telemetry_ref`, `quality`, `measurements` (`overall` 与 `phase:n`), `segments`, `threshold_flags`, `alarms`, `descriptions`, `semantic_status` |
| `vision` | `status` (`PENDING`/`NO_IMAGE`/`DEFECT_FOUND`/`NO_DEFECT`/`FAILED`), `findings`, `summary`, `failed_images`, `artifact_ids` |
| `manual` | `status` (`PENDING`/`HIT`/`NO_HIT`/`FAILED`), `evidences`, `mechanism`, `requirements`, `actions`, `retrieval_rounds`, `reranked`, `reviewed`, `degraded`, `generation_status` |
| `reasoning` | `proposal`, `hypotheses`, `evidence_sources`, `summary`, `conflicts`, `limitations`, `insufficient_evidence`, `error` |
| `alert` | `severity` (`NONE`/`NOTICE`/`DANGER`), `popup_required`, `has_ai_conflict`, `alert_id`, `title`, `hard_triggers`, `safety_measures`, `handling_and_diagnosis_guide`, `disclaimer` |
| `session` | `turn_count`, `repair_steps` (`RepairStep` 含 `origin_turn_index`/`origin_node_id`), `turns` (`ConversationTurn` 含 `lead_in`、`logic_chain`、`assistant_reply`、`rule_review` 与 `flagged_node_ids`) |
| `archive` | `archived_at`, `archive_sha256`, `traceability` |
| `workflow` | `schema_version` (`"5.0"`), `evidence_sources`, `evidence_refs`, `evidence_summary`, `degraded_steps`, `issues` |

## 3. 证据白名单与隐藏绑定防伪闭环

- **重物外存**：原始时序 `DataFrame`、完整检索 `Document` 与图像字节均不进入 `DiagnosisState`，仅存入 SQLite `diagnosis_artifacts` 并在 State 保留结构化指标与 `artifact_id`。
- **工具调用绑定 + 双重不可见隔离**：`assistant_reply` 基于真实 `upstream_catalog`（`turn:*`、`metric:*`、`segment:*`、`flag:*`、`alarm:*`、`vision:*`、`manual:*`、`step:*`）经 `EmitLogicNodeTool` 建立 `LogicBinding` 偏移与引用；确定性清洗剥离 `claim`/`lead_in`/`assistant_reply` 中任何泄漏的内部标识，且多轮历史 `prior_turns` 只回传纯净文本，保证前端渲染清晰、模型上下文干净、程序层却具备可点击跳转的精确锚点。
