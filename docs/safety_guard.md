# 安全门禁：当前实现

依据 `rules/safety_guard.py`、`rules/ram_matrix.json`、`rules/thresholds.py`，核实日期 2026-11-17。
这是代码现状说明，不是生产安全认证或重新核验后的标准解释。

## 输入和输出

`SafetyGuardEngine.evaluate(DiagnosisState) → SafetyState(verdict=SafetyVerdict(...))`。
不调用 LLM。读取时序质量、测量值、规则码、视觉发现、工程师文本、归因提议/冲突、
设备身份与 workflow；故障模式基准风险来自 JSON 矩阵。

verdict 包含 decision、risk_level、failure_mode、rule_hits、reasons、rule_version、input_hash。
`frozen=True` 限制字段重新赋值，内部 list 不是深层不可变。相同输入/配置可验证重放；
规则版本只是配置中的版本字符串，不会自动检测阈值文件变更。

## 评估顺序与决策优先级

引擎先收集停机线、数据充分性、设备名单和证据冲突，再确认故障模式、评估风险并决定决策。
时序红线既检查规则码，也直接检查部分关键物理测量值。

| 决策优先级 | 条件 | 结果 |
|---|---|---|
| 1 | CRITICAL 风险（包括停机线触发） | BLOCK |
| 2 | 全要素真空，或 data/vision 明确 FAILED | INSUFFICIENT_DATA |
| 3 | 手册失败/无命中、归因失败、流程降级 | MANUAL_REVIEW |
| 3a | 证据不足 | INSUFFICIENT_DATA |
| 3b | 高危设备名单 | MANUAL_REVIEW |
| 4 | 证据冲突或声称使用不存在输入 | MANUAL_REVIEW |
| 5 | PARTIAL 且归因置信度 LOW/UNKNOWN | MANUAL_REVIEW |
| 6 | HIGH 风险 | MANUAL_REVIEW |
| 7 | MEDIUM 风险 | 仅 HIGH 置信度且无 degraded_steps 时 PASS，否则 MANUAL_REVIEW |
| 8 | LOW 风险 | PASS |

因此同时有红线和视觉冲突时，结果仍为 BLOCK；旧文档所述“红线冲突一定转人工”与代码不符。
人工审核状态不会由这里写入，图也不会因 MANUAL_REVIEW 自动挂起。

## 动作保护及报告

`safety_guard_node` 在 evaluate 后调用 apply_action_protection，并同时返回 safety 与 manual：

- BLOCK：覆盖常规建议，生成停机、隔离等安全动作文本。
- INSUFFICIENT_DATA：覆盖为数据复勘任务。
- MANUAL_REVIEW：将人工复核要求置顶，保留其余建议供审阅。
- PASS：保留已有建议。

reporter 始终执行，只根据 decision 选择逻辑 dispatch 类型。这里没有设备控制、工单 API、
数字签名或人工恢复实现，不能将建议文本理解为已经下发的操作。

## 当前限制

- manual FAILED/NO_HIT、归因失败、流程降级已阻止自动放行；红线仍最高优先。
- workflow.degraded_steps 由汇聚、手册及归因节点维护；规则版本更新为 1.1.0。
- 归因 proposal 在部分情况下被门禁沿用；“确定性裁决”不等于每类故障都有独立事实判据。
- 输入哈希覆盖规则版本和所用 State 区域，不是全部源资料/阈值文件的内容哈希。
- 规则阈值出处来自仓库自身声明，本次没有重新审核其现场适用性。

测试见 tests/test_safety_guard.py；新增失败路径的主图验证见 tests/test_demo_pipeline.py。
