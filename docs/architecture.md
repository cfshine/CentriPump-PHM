# 实际流程、State 与模块契约

核实日期：2026-11-17。依据当前源码和本机执行，区别“有代码”“接入主图”“已运行验证”。

## 1. 从入口到报告

调用方创建 trace_id 和初始状态，调用 `run_diagnosis(state, report_path=...)`。
入口校验传入 trace_id 与 context 一致，通过 `invoke_graph` 注入 LangGraph 配置，
约定 thread_id = trace_id。函数返回图的原始结果；需要完整模型时使用
`DiagnosisState.model_validate(result)`。报告是图执行成功后的入口导出步骤。

```mermaid
flowchart TD
    A[create_initial_state] --> B[run_diagnosis]
    B --> C[start_node]
    C --> D[engineer_text]
    C --> E[data: run_data_agent]
    C --> F[vision: vision_node]
    D --> G[evidence_merge]
    E --> G
    F --> G
    G --> H[manual]
    H --> I[reasoner]
    I --> J[safety_guard]
    J --> K[reporter]
    K --> L[入口按需写 Markdown 和 JSON]
```

`graph.py:build_diagnosis_graph` 注册九个主图节点。三个证据节点以列表边连接到汇聚节点，
全部结束后继续。不存在 router 条件边、安全结果条件边或人工审核节点。
`diagnosis_graph` 在导入模块时编译并建立 SQLite 连接，不是每次请求重建。

## 2. 全局 State 的十个顶层区域

定义：`src/schemas/state/diagnosis.py`。State 不是任意字典，也不是 Agent 对话消息列表。
每个区域是 Pydantic 模型；`extra='forbid'` 禁止未声明字段。

| 区域 | 主要字段 | 当前生产者 / 消费者 |
|---|---|---|
| context | trace_id, device_id, start_time, end_time, alarm_code, user_query, image_refs, analysis_mode, telemetry_uri, manual_uri | 调用方创建；start_node 可补时间；各业务节点读取 |
| engineer_text | status, text, summary | engineer_text_node 写；manual、reasoner、门禁读 |
| data | telemetry_ref, quality, measurements, segments, threshold_flags, alarms, descriptions | 数据子图写；manual、reasoner、门禁、reporter 读 |
| vision | status, findings, summary | 视觉节点写；manual、reasoner、门禁、reporter 读 |
| manual | status, evidences, mechanism, requirements, actions | manual 写；门禁可覆盖 actions；reasoner、reporter 读 |
| reasoning | proposal, hypotheses, evidence_sources, summary, insufficient_evidence, conflicts | reasoner 写；门禁读 |
| safety | verdict | SafetyGuardEngine 生成，safety_guard_node 写；reporter 和报告读 |
| human | reviews: list[ReviewRecord] | 仅定义，当前图没有生产者或审核消费者 |
| delivery | diagnosed_at, report_sha256, report_uri, traceability | reporter 写；入口报告导出读 |
| workflow | schema_version='2.0', degraded_steps | 初始默认值；门禁读取 degraded_steps，当前节点没有维护它 |

`create_initial_state` 显式要求非空 trace_id、device_id，接收时间、文本、告警和图片。
新增运行字段目前不在该工厂函数签名中，由调用方更新 `state.context`，演示脚本即如此。
`analysis_mode` 只决定数据子图是否调用 LLM，不是全系统禁止联网开关：有图时仍会调用视觉模型。
`telemetry_uri` 当前表示本地 CSV 文件路径；空值表示 SQLite。`manual_uri` 表示本地 JSON 规程路径。

### 共享类型和状态

- `Measurement`：name、value、unit、segment、起止时间。窗口级为 overall，分段级为 phase:n。
- `EvidenceRef`：kind、id、locator，分别标识阈值、指标、视觉、手册、规则、工程师文本等来源。
- `Confidence`：UNKNOWN / LOW / MEDIUM / HIGH，是证据把握程度，不是概率。
- `FailureMode`：NORMAL、BEARING_DEGRADATION、CAVITATION、SEAL_LEAK、MOTOR_OVERLOAD、
  HYDRAULIC_IMBALANCE、INSUFFICIENT_EVIDENCE、UNKNOWN。词表比当前 reasoner 分支覆盖更广。
- data.quality.status：PENDING / EMPTY / FAILED / OK / PARTIAL。
- vision.status：PENDING / EMPTY / FAILED / NO_IMAGE / NO_DEFECT / DEFECT_FOUND；EMPTY 可由类型表达，正常节点路径主要使用后四项。
- manual.status：PENDING / EMPTY / FAILED / HIT / NO_HIT；默认硬编码分支当前总是返回 HIT。

### 写权限与序列化

`validation.py:node_output` 在节点返回时检查顶层键白名单，并使用 SqliteSaver 默认 serde
做值的序列化往返比较。它不自动完成整个更新对象的业务语义校验，也不阻止函数内原地修改输入。

| 节点 | 允许返回的顶层键 |
|---|---|
| start_node | context |
| engineer_text | engineer_text |
| data / analyze / summarize | data |
| vision | vision |
| evidence_merge | 无，返回 {} |
| manual | manual |
| reasoner | reasoning |
| safety_guard | safety、manual |
| reporter | delivery |

没有 human、workflow 的写入节点；追加审核记录和降级列表目前也没有 reducer 约束。
`SafetyVerdict(frozen=True)` 阻止属性重赋值，但内部 list 仍可变；不能把它描述为深层不可变。

## 3. 逐节点行为

| 节点 | 输入与处理 | 输出、空输入和错误 |
|---|---|---|
| start_node | 读取时间窗口，任一端缺失则将两端都改为当前时刻前 30 分钟至当前时刻 | 仅必要时更新 context；不生成 trace_id、不做路由 |
| engineer_text | strip(user_query)，记录原文 | 有文本 RECORDED，summary 同原文；无文本 EMPTY；没有 LLM 解析 |
| data | quality 非 PENDING 直接复用，否则调用数据子图 | 子图仅回写 data；异常被主节点记为 FAILED；复用也包括旧 FAILED/EMPTY，重试需要显式重置 |
| vision | status 非 PENDING 直接复用；有图才调用专项管道 | 无图 NO_IMAGE；整体异常 FAILED；部分图片失败可以仍输出成功状态并在摘要留限制 |
| evidence_merge | 检查三路产出并记录日志 | 返回 {}；同步屏障，不创建“统一证据对象” |
| manual | manual_uri 有值则本地关键词匹配；否则按规则码、告警、文本、缺陷匹配硬编码规程 | 写 ManualState；没有调用组员 manual_agent.run；本地文件读取异常会向上传播 |
| reasoner | 保留已有 proposal；否则按轴承阈值、气蚀阈值、LEAK 视觉、证据缺失和正常兜底顺序判断 | 写 ReasoningState；无 LLM；支持来源按可用证据区域登记，不表示每份内容都参与了独立因果推断 |
| safety_guard | 读数据、视觉、reasoning、workflow 等，执行门禁和动作保护 | 写 safety 和仅替换 actions 的 manual 副本；保持固定图路径 |
| reporter | 从各证据和 verdict 构造溯源，计算哈希、交付类型 | 写 delivery；不输出完整报告正文、不写业务数据库、不调用工单系统 |

数据子图：`START → analyze → summarize → END`，自身无持久化 checkpointer。
主节点通过普通函数 `run_data_agent` 显式 invoke 子图，并只取其 data 区域返回。

## 4. Data、Vision、RAG 的真正边界

- Data：`query_scada_telemetry` 按设备/闭区间查 SQLite 或 CSV；analyzer 做分段统计和规则；
  summarize 的线上模型只描述已计算事实，证据标识经白名单过滤。详见模块 README。
- Vision：VisionImage / Observation 是内部模型；逐图转为公共 VisionFinding，
  confidence 数值分档为枚举。只有 abnormal 观测成为缺陷，其他观测留在 summary。
- RAG：已有独立 AgentResult，不是 DiagnosisState。结果是检索片段，不是机理/动作生成结果；
  接入需要适配和后续结构化生成，详见 [RAG 接入核实](rag_integration.md)。

## 5. 存储、配置与运行范围

| 资源 | 位置与生命周期 | 实际内容 |
|---|---|---|
| 业务 SQLite | settings.DATABASE_PATH，默认 data/scada.db，相对路径锚定项目根 | scada_telemetry 表；Integer SQLite 主键、自增、两个普通联合索引，未设置设备时间唯一约束 |
| 主图 checkpoint | PHM_CHECKPOINT_DB 或 data/checkpoints.db；默认相对进程 cwd | LangGraph 状态和执行记录；导入 graph 即连接 |
| 演示 checkpoint | 脚本默认 data/demo_checkpoints.db，可用环境变量覆盖 | 演示任务状态 |
| 图片 | context.image_refs 中的 URI | 字节/base64 仅在视觉调用中使用，不写 State |
| 报告 | runner 指定路径，旁边写同名 JSON | Markdown 正文和完整最终 State；不是数据库中的业务报表 |
| 向量库 | 独立模块计划使用 manual_agent/chroma_db，knowledge_base 集合 | 当前机器目录不存在，主图不使用 |
| 日志 | logs/app.log，队列和轮转 | 关联 trace/thread/node，尚无统一 token 或 Span 指标 |

SQLite 使用 WAL、foreign_keys 和连接 timeout；会话成功提交、异常回滚、最终关闭。
本次迁移替换的是代码和配置，没有连接或搬运历史 MySQL 数据。

配置来源以实际读取为准：数据库使用 config_loader 的 Pydantic Settings；模型使用 .env/环境变量；
只有 data_agent.yaml 和 vision_agent.yaml 被当前主图对应模型路径读取。
config.yaml 当前是说明性配置，未接入统一 YAML 加载；router/manual/reasoner/reporter.yaml
也不是当前这些主图节点的实际 Prompt 来源。独立 RAG 的 Prompt 在 manual_llm.py 内。

## 6. 核实出的限制与下一步候选

1. RAG 的包导入、依赖、模型和索引需要先具备，再建立 State 适配；不能拿关键词命中替代验证。
2. reasoner 现在不是模型推理；人工审核也没有挂起恢复或外部服务。
3. FAILED 门禁已覆盖 data/vision；manual 的失败/拒答尚未成为门禁的明确输入契约。
4. `degraded_steps` 没有维护，视觉部分失败和 RAG 降级状态也无法完整进入风险判断。
5. 时间输入未统一：缺省窗口用本机 naive 时间，演示数据约定 UTC，带偏移输入尚缺规范化策略。
6. 规则阈值来自项目文件；本次没有重新验证其标准适用性。模型 temperature=0 也不保证逐字重放。
7. 当前枚举 checkpoint 反序列化有未来严格模式警告；serde 白名单和回放兼容性需后续处理。
8. 包命令、依赖清单和运行入口尚未统一；本次未做新环境安装验收。

本次范围是核实、文档收敛，以及提交已完成的 SQLite/DeepSeek 更新；以上接口改造待讨论后实施。
