# 硬性安全提醒、逻辑链绑定复审与连续排障循环（Schema 5.0）

说明 `rules/safety_notice.py`、`rules/thresholds.py`、逻辑链工具绑定模块 `src/orchestrator/logic_chain.py`、独立复审链 `rule_reviewer` 以及多轮连续排障存档机制的触发条件与契约。

## 1. 硬性安全提醒引擎（只提醒，不拦截不篡改）

`build_safety_notice(DiagnosisState)`（位于 `rules/safety_notice.py`）全程不调用大模型，仅依据客观测量、视觉观测与现场输入文本生成 `AlertState`，从不删改 `manual.actions` 或阻塞助理回复：

| 级别 (`severity`) | 自动弹窗 (`popup_required`) | 触发条件 |
| :--- | :---: | :--- |
| `DANGER` | 是（红色安全通知窗） | 命中停机红线标志（含驱动端 `temp_de` 与非驱动端 `temp_nde >= 80℃`、振动 `>= 4.50 mm/s`、入口压 `<= -0.055 MPa`、温升急剧恶化）、过载 `CURRENT_HIGH` 伴入口低压或任意活跃段低流量（`< 85 m³/h`）、视觉检出任意 `SEVERE` 严重缺陷、输入文本出现高危词（冒烟/起火/喷溅/抱死/断裂等），或 `rule_reviewer` 检出 AI 建议与硬性规程冲突 |
| `NOTICE` | 否（标题旁提示胶囊） | 触发预警级 `threshold_flags`（含 `temp_nde >= 70℃`）、`MODERATE`/`MINOR` 视觉缺陷、跨模态证据矛盾，或问答涉及拆解/更换/松开/解体类操作 |
| `NONE` | 否 | 各项实测与输入均处正常巡检或无风险状态 |

- **优先级声明**：`AlertState.disclaimer` 明确智能助理意见仅供参考、不可作为权威信源；红色弹窗同步给出硬性触发依据、必落安全措施（停机切换、断电挂牌 LOTO、自然冷却 `< 50℃`、闭阀泄压 `0 MPa`）与应急诊断指引。

## 2. 诊断逻辑链隐藏绑定与回复前独立复审

1. **工具调用生成带绑定逻辑链**：`assistant_reply_node` 调用 `EmitLogicNodeTool` 与 `FinalizeDiagnosisTurnTool` 按 `OBSERVATION → INFERENCE → ACTION` 构建逻辑链，每条陈述通过 `LogicBinding` 指向 `upstream_catalog` 中真实的传感器指标、状态分段、规则码、报警码、视觉缺陷、手册引文或前文对话（带子串偏移 `char_start`/`char_end`）。
2. **上下文与用户双不可见**：`sanitize_visible_text` 自动清除任何意外写入正文或 `lead_in` 的内部 `source_id`/`[N1]`；后续回合喂给大模型的 `prior_turns` 只保留纯净 `engineer_input` 与 `assistant_reply`，避免绑定元数据干扰后续推理。
3. **基于绑定对照表的独立 AI 规则复审（`rule_reviewer`）**：`rule_reviewer_node` 接收每条逻辑节点与其绑定上游条目的地面真值对照表 `logic_chain_audit` 核查五大安全底线及证据一致性。冲突节点 ID 记入 `RuleReviewResult.flagged_node_ids`（前端以 `复审存疑` 徽标醒目标出），并通过 `merge_review_conflict_into_alert` 触发红色安全通知窗，**始终保留原文本供工程师核对**。

## 3. 多轮连续排障循环与存档

- **多轮问答续接**：调用 `src/orchestrator/runner.py` 的 `run_followup`（或 `POST /api/archives/{trace_id}/turns`），在同一 `trace_id` 上同步已完成步骤 `checked_step_ids` 并提交新提问：
  - **纯文字追问/步骤汇报**：复用意有 `data`、`vision` 与 `reasoning`，仅补充检索与生成新一轮带绑定的逻辑链回复和步骤清单（已勾选完成的步骤自动保留）。
  - **补传修后照片或复测时间窗**：将新照片追加并置 `vision.status = "PENDING"`，或更新 `start_time`/`end_time` 置 `data` 为初始状态，重新触发感知、归因与硬性安全提醒评估（实测指标恢复正常后自动解除 `DANGER` 弹窗）。
- **无时间窗首轮问诊**：当 `start_time` 与 `end_time` 均为空时，`start_node` 与 `data_node` 直接以纯问答模式跳过 SCADA 查库，不因缺失数据阻断技术答复。

验证命令：`.venv/Scripts/python.exe -m pytest tests/test_safety_notice_and_loop.py tests/test_logic_chain_and_archive.py -q`。
