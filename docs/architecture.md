# 主图与 State：实现后的接口

2026-11-17 更新。固定九节点拓扑保持不变；不新增顶层源码目录。

## 主图节点

| 节点 | 实际行为 | 写入区域 |
|---|---|---|
| start_node | 非空任务身份校验；带偏移输入转 UTC naive；无偏移按 UTC；补缺失一端；拒绝逆序 | context |
| engineer_text | online 调 TextExtraction，摘录逐字核验；offline 原文记录；失败保留原文并记 FAILED | engineer_text |
| data | run_data_agent 私有子图：fetch → analyze → summarize；统计/规则与模型描述分开记状态 | data |
| vision | 有图在线执行专项管道；无图 NO_IMAGE；逐图失败清单；离线有图记 FAILED | vision |
| evidence_merge | 汇总实际来源、证据白名单、摘要、错误和降级，承担并行汇合 | workflow |
| manual | 默认组员 RAG；keyword 仅显式启用；检索/生成错误独立记录 | manual、workflow |
| reasoner | online 调 ReasoningDraft，验证并规范化所有证据引用；offline 规则；失败记不足和降级 | reasoning、workflow |
| safety_guard | 纯规则裁决、动作覆盖；无 LLM 决策 | safety、manual |
| reporter | 裁决摘要、动作条目、真实 locator、去重证据链、内容哈希；无裁决拒绝交付 | delivery |

run_diagnosis 校验 trace_id 一致性并令 thread_id 相同，图结束后按 report_path 写 Markdown 和 JSON。
main.py 支持 --state/--report、--resume/--approval、--inspect，--export-graph 保留绘图功能；包命令尚需安装形态验证。

## 十个 State 区域

| 区域 | 关键内容和契约 |
|---|---|
| context | 任务、设备、时间、告警、图片、analysis_mode、manual_backend、CSV/规程 URI |
| engineer_text | status、text、summary、observations、requests、error |
| data | 遥测引用、quality、测量、分段、规则码、报警、描述；semantic_status/error 独立于统计质量 |
| vision | status、findings、summary、failed_images |
| manual | status、backend、证据、机理、规程、动作；检索轮次、子问题、拒答、重排、审阅、模型名称、生成状态、error |
| reasoning | proposal、hypotheses、support/contradicting refs、conflicts、limitations、insufficient_evidence、method、error |
| safety | 确定性 SafetyVerdict：decision/risk/failure_mode、规则版本、输入哈希、命中及理由 |
| human | 仅保留审核记录模型；当前主图没有人工审核节点 |
| delivery | 时间、URI、哈希、溯源、dispatch_type、summary、action_items |
| workflow | schema_version=2.2、degraded_steps、issues、evidence_sources、evidence_refs、evidence_summary |

create_initial_state 现在可直接指定运行模式、手册通道和本地 URI。
Pydantic extra=forbid；node_output 强制顶层写权限和 checkpoint serde 往返检查；主图共用显式允许的公共模型/枚举 serde，严格模式已验证。
并行节点不写 workflow，汇聚后顺序节点维护它，避免并行覆盖。
SafetyVerdict 的 frozen 仍是浅层字段冻结，内部 list 不是深层不可变。

## 真实证据约束

- Measurement：名称、数值、单位、窗口、overall/phase:n，原始 DataFrame 不进 State。
- EvidenceRef：kind、id、locator。汇聚节点收录真实工程师文本、整体指标、阈值和成功图片。
- RAG 证据加入白名单后，规程提炼的 source_ref 必须属于实际召回片段。
- 归因必须引用允许的 kind/id；规范定位从真实证据覆盖回写，拒绝模型伪造引用。
- 非“不足”故障提议没有支持证据时按生成失败处理；安全层继续独立检查事实与风险。
- Reporter 哈希覆盖最终裁决、受保护动作与完整证据链，不是 Markdown 整文件哈希。

## 模式与失败

online：文本/数据/手册生成/归因使用模型，RAG 开启重写和按需检索审阅。
offline：不调用远程模型；RAG 仍可使用已缓存的本地 embedding/CrossEncoder，关闭语言模型重写/审阅，
仅摘录已召回规程原文；reasoner 使用规则。有图片但 offline 时明确报未执行。

数据模型描述失败不会抹去已完成的统计，通过 semantic_status/error 和 workflow 标记。
manual FAILED、NO_HIT、生成失败或重排/重写降级均有明确状态；不自动伪装为关键词成功。
reasoner 失败输出不足提议并记录 error。已有非 PENDING data/vision 仍复用，重试须重置状态。

## 存储和配置

- SQLite 业务库：data/scada.db，相对 DATABASE_PATH 锚定项目根，自动建表、WAL、会话提交/回滚。
- 主图：SqliteSaver，PHM_CHECKPOINT_DB 覆盖位置；默认 data/checkpoints.db 仍相对 cwd。
- RAG：组员 Chroma 集合 knowledge_base，VECTOR_DB_DIR 可覆盖；模型和索引不入库。
- 报告：本地 Markdown/JSON；图片：只保存 URI；日志：logs/app.log。
- .env/环境变量提供模型和数据库设置；实际 Prompt 为 router/data_agent/vision_agent/manual/reasoner YAML。
- config.yaml 尚不是统一运行配置来源；reporter.yaml 未使用，Reporter 采用确定性组装。

## 验证边界

真实本地 SQLite → Dense → CrossEncoder → 原文规程 → 规则归因 → 门禁 → 报告已通过。
实际全在线与附热像图的多模态全图已成功；早先 TLS 连接中断也验证了降级路径。
模型以项目阈值和规则目录判断数值，不将缺资料、竞争假设或不同测温口径自动混为 conflicts；待核验项保存到 limitations。
外部工单接口和人工审核恢复不属于当前固定主图实现，尚无这些外部闭环验收。

## 私有边界与正式归档（schema 2.2）

Data 节点只向子图传 DataRequest，Vision 只向流水线传 VisionAgentState，RAG 子图只接收 ManualRequest。
子图不再使用 DiagnosisState；原始采样、完整检索 Document 和逐图观测存业务表，State 保存 artifact 引用。
主图同步持久化，两子图继承；暂停不生成最终归档。详见 [State 流转约定](state_flow.md)。
