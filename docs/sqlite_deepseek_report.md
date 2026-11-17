# 离心泵诊断报告

- 诊断编号：`demo-bearing-f2c595872993`
- 设备：`PUMP-DEMO-BEARING-01`
- 数据窗口：2026-11-17T00:00:00 ～ 2026-11-17T00:30:00（案例时间为 UTC）
- 报告生成时间：2026-11-17T11:32:22（运行环境本地时间）
- 运行模式：`online`

## 结论

安全裁决：**BLOCK**；风险等级：**CRITICAL**。
故障模式：`BEARING_DEGRADATION`。

故障模式是基于现有证据的候选判断，润滑失效、疲劳损伤等具体根因仍须停机检查确认。

## 输入与执行情况

工程师描述：合成演示：驱动端轴承逐渐发热并伴随振动升高，请排查。未提供照片。

| 环节 | 结果 |
|---|---|
| 工程师文本 | RECORDED |
| 时序分析 | OK，361 点； |
| 视觉分析 | NO_IMAGE；无图片：未提供现场图片，跳过视觉分析 |
| 规程检索 | HIT，1 条 |
| 综合归因 | 综合【DATA, MANUAL, ENGINEER_TEXT】得出初步判断：驱动端轴承干摩擦或疲劳劣化。 |

时序数据描述由 DeepSeek 在线生成；故障归因与安全裁决仍采用项目现有规则。手册采用本地关键词检索，未调用向量 RAG。自制演示规程不替代正式手册。

时序来源：`sqlite.scada_telemetry`

## 数据现象描述

- [TREND] 00:05:00 起驱动端温度由平稳转为持续爬升，斜率约 1.5 ℃/min，窗口内最高达 85.5 ℃，而此前 NORMAL 段维持在 48.0 ℃ 且斜率为 0。（证据：slope_temp_de, max_temp_de）
- [THRESHOLD] 驱动端温度在 DEGRADING 段越过停机线，命中 BEARING_TEMP_DE_TRIP；同时段内还命中 BEARING_TEMP_DE_RAMP_SHARP（约自 00:05:55 起）。（证据：BEARING_TEMP_DE_TRIP, BEARING_TEMP_DE_RAMP_SHARP, max_temp_de）
- [TREND] 驱动端振动同步由 1.5 mm/s 起持续上升，斜率约 0.15 mm/s/min，窗口内最高 5.25 mm/s。（证据：max_vib_de, VIB_DE_TRIP）
- [THRESHOLD] 驱动端振动越过国标停机线，命中 VIB_DE_TRIP，并命中 VIB_DE_DOMINANT（驱动端振动显著高于非驱动端）。（证据：VIB_DE_TRIP, VIB_DE_DOMINANT, max_vib_de）
- [CORRELATION] 驱动端温度与驱动端振动在 00:05:00 后同向上升，而非驱动端温度（最高 45.0 ℃）与振动（最高 1.4 mm/s）全程保持平稳。（证据：slope_temp_de, max_vib_de, max_temp_nde）
- [ALARM] 窗口内出现过报警码 TAHH-101；流量（均值约 100 m³/h）、出口压力（0.312 MPa）与电机电流（22.5 A）全程基本不变，未发生停机。（证据：avg_flow）
## 窗口统计

| 指标 | 数值 | 单位 |
|---|---:|---|
| total_points | 361 | count |
| phase_count | 2 | count |
| max_temp_de | 85.5 | ℃ |
| max_vib_de | 5.25 | mm/s |
| max_temp_nde | 45 | ℃ |
| max_vib_nde | 1.4 | mm/s |
| avg_flow | 100.015 | m³/h |
| min_press_in | 0.02 | MPa |

## 分段与规则

| 阶段 | 开始 | 结束 | 点数 | 命中规则 |
|---|---|---|---:|---|
| NORMAL | 2026-11-17T00:00:00 | 2026-11-17T00:04:55 | 60 |  |
| DEGRADING | 2026-11-17T00:05:00 | 2026-11-17T00:30:00 | 301 | BEARING_TEMP_DE_TRIP, BEARING_TEMP_DE_RAMP_SHARP, VIB_DE_TRIP, VIB_DE_DOMINANT |

安全门禁判定理由：

- 触发紧急停机线/急剧恶化判据【BEARING_TEMP_DE_RAMP_SHARP】: 驱动端温度急剧恶化 (依据: 规范 5.2)。
- 触发紧急停机线/急剧恶化判据【BEARING_TEMP_DE_TRIP】: 驱动端温度超停机线 (依据: GB 50275-2010 / 规范第三节)。
- 触发紧急停机线/急剧恶化判据【VIB_DE_TRIP】: 驱动端振动超国标停机线 (依据: GB 50275 附录 A)。

## 规程证据

### DEMO-BEARING-MANUAL / bearing-01

位置：1. 驱动端轴承温振异常（演示资料）；检索方式：KEYWORD；匹配词覆盖率：0.60。

演示案例采用项目 rules/thresholds.py 的判据：驱动端轴承温度达到80℃或振动达到4.5mm/s触发停机线。温振同步恶化时应优先核验轴承及润滑系统，具体根因须检查确认。

## 安全处置与后续核验

1. [HIGH] 【安全门禁最高级指令】立即执行紧急切机停运操作！禁止带病维持运转，防范轴承烧死或介质爆炸事故！（依据：`CRITICAL_BLOCK`）
2. [HIGH] 切断机泵主电源并实施安全挂牌上锁 (LOTO)，通知工艺管网值班长启动备用机泵切换。（依据：`LOTO_PROCEDURE`）

上述为诊断建议；本次运行未连接控制系统，也未实际停机或下发工单。

## 溯源与完整性

- 规则版本：`1.0.0`
- 门禁输入 SHA-256：`33cbfbd288fabd64ab6a6515f7cdc1524f46a2ab4df2a3934563d6693c210984`
- 裁决与证据链 SHA-256：`3120a0792f7a206030c55791ecd3d83f5500af8f68489601a24b6ec153a512f9`（不代表整份 Markdown 文件哈希）
- 逻辑交付地址：`dispatch://emergency_shutdown/PUMP-DEMO-BEARING-01/demo-bearing-f2c595872993?sha256=3120a0792f7a206030c55791ecd3d83f5500af8f68489601a24b6ec153a512f9`
- 完整状态档案：`sqlite_deepseek_report.json`

- 输入文件：`E:\vscode\CentriPump-PHM\data\manuals\demo_bearing_manual.json`；SHA-256：`639b61807a95903ab517a44fdc4eaa3eedbf16df0de0d603a2aa0106c94d9b1b`

- THRESHOLD: `BEARING_TEMP_DE_TRIP` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- THRESHOLD: `BEARING_TEMP_DE_RAMP_SHARP` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- THRESHOLD: `VIB_DE_TRIP` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- THRESHOLD: `VIB_DE_DOMINANT` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- MANUAL: `DEMO-BEARING-MANUAL#bearing-01` — page 0 · 1. 驱动端轴承温振异常（演示资料）
- RULE: `BEARING_TEMP_DE_RAMP_SHARP` — rules/safety_guard.py
- RULE: `BEARING_TEMP_DE_TRIP` — rules/safety_guard.py
- RULE: `VIB_DE_TRIP` — rules/safety_guard.py
