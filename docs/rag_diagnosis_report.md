# 离心泵诊断报告

- 诊断编号：`demo-bearing-242b29a2f66e`
- 设备：`PUMP-DEMO-BEARING-01`
- 数据窗口：2026-11-17T00:00:00 ～ 2026-11-17T00:30:00（UTC，无偏移输入按 UTC 解释）
- 报告生成时间：2026-11-17T12:14:17（运行环境本地时间）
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
| 规程检索 | HIT，3 条 |
| 综合归因 | 驱动端温度自 00:05:00 起持续爬升（约 1.5 ℃/min，最高 85.5 ℃，正常段约 48 ℃）并越过 80 ℃ 停机线，同时驱动端振动同向上升（约 0.15 mm/s/min，最高 5.25 mm/s，正常段约 1.5 mm/s）并越过 4.5 mm/s 停机线；非驱动端温度（45.0 ℃）与振动（1.4 mm/s）全程平稳，驱动端振动显著高于非驱动端。按演示手册，该温振同向上升且集中于驱动端的特征应将轴承及其润滑系统异常列为候选故障，并优先核验驱动端测点与轴承部位。但手册明确不能仅据此断言具体损伤、干摩擦或润滑脂耗尽，故此处仅表述为待核验的轴承退化候选模式，根因未确定；且无现场图片、无检修与润滑记录，证据强度为中等。 |

数据描述状态：OK；归因方式：llm。
手册通道：rag；生成状态：OK；检索轮数：1；已重排：True；已审阅：False。

本次使用组员向量 RAG；片段分数为召回余弦分，重排分单独保存。

Embedding：`BAAI/bge-small-zh-v1.5`；重排模型：`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`。

本报告不能替代正式设备手册与现场审核；自制案例只用于集成验证。

时序来源：`sqlite.scada_telemetry`

## 数据现象描述

- [TREND] 00:05:00 起驱动端温度由平稳转为持续爬升，斜率约 1.5 ℃/min，至窗口末最高达 85.5 ℃（正常段维持在 48 ℃ 左右）。（证据：slope_temp_de, max_temp_de）
- [THRESHOLD] 驱动端温度在 DEGRADING 段越过停机线，命中温度超停机线规则；同时命中温度急剧恶化规则，恶化约自 00:05:55 开始。（证据：BEARING_TEMP_DE_TRIP, BEARING_TEMP_DE_RAMP_SHARP, max_temp_de）
- [TREND] 驱动端振动同步上升，斜率约 0.15 mm/s/min，最高达 5.25 mm/s（正常段约 1.5 mm/s），并越过国标停机线。（证据：max_vib_de, VIB_DE_TRIP）
- [CORRELATION] 驱动端温度与振动在 00:05:00 后同向上升，而非驱动端温度（最高 45.0 ℃）与振动（最高 1.4 mm/s）全程保持平稳，驱动端振动显著高于非驱动端。（证据：max_temp_de, max_vib_de, VIB_DE_DOMINANT）
- [ALARM] 窗口内出现过报警码 TAHH-101，与驱动端温度越限现象同时存在。（证据：max_temp_de）
- [OTHER] 流量（均值约 100 m³/h）、出口压力（0.312 MPa）与电机电流（22.5 A）全程基本不变，窗口内未发生停机。（证据：avg_flow）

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
- 归因引擎检出跨模态冲突: 报警码 TAHH-101 与驱动端温度越限同时出现，但未提供该报警码的定义与触发条件，无法确认其与温度测点是否同源，存在解释不确定性。
- 归因引擎检出跨模态冲突: 驱动端温度与振动均越过停机线且温度急剧恶化，但窗口内未发生停机，说明现场联锁/停机逻辑状态与阈值判据不一致，需核对。
- 归因引擎检出跨模态冲突: 入口压力最低 0.02 MPa 偏低，与气蚀方向存在弱关联，但流量、出口压力、电流稳定又与该方向不符，构成证据张力。
- 归因引擎检出跨模态冲突: 温振异常可能源于轴承本体，也可能源于传感器或安装状态异常，现有数据无法区分，二者互为竞争解释。

## 规程证据

### 09570545d7d84ec16290dd4e96ce921b / 9a0055d80e76c3caa9b922f697bd688a

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.815；重排分：0.9944238066673279。

## 驱动端轴承温振异常的排查
驱动端轴承温度持续上升并伴随驱动端振动同步升高，应将轴承及其润滑系统异常列为候选故障。非驱动端温振稳定时，可优先核验驱动端测点和轴承部位；不能仅据此断言具体损伤、干摩擦或润滑脂耗尽。
本案例引用项目阈值：轴承温度预警为70℃、停机线为80℃；振动预警为3.5mm/s、停机线为4.5mm/s。达到停机线或急剧恶化判据时，应按现场批准规程停机、隔离并防止意外启动。
现场工程师应在隔离并确认冷却后核验传感器和安装状态，检查润滑油脂、轴承游隙及磨损证据。需要补充检修记录、润滑记录和现场测量。复测温振并完成责任工程师审核后，方可按现场规程决定是否恢复运行。

### 514118170c26589aae072ea1b7f65be1 / 259936353ac4d6e9c21d4ecc030b1384

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.603；重排分：0.4268823266029358。

# 自制离心泵诊断演示手册
本资料仅用于软件集成测试，不是厂家手册或正式运维规程。

### 240cf0c1a889b1ed3af62b5fe25ce243 / a612788d22d18d04fbfdb2f46cfdc3cc

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.552；重排分：0.16498301923274994。

## 水力与气蚀的对照排查
入口压力降低并出现流量或出口压力显著波动时，应核验吸入管路、液位和过滤器。单纯驱动端温振升高而入口压力、流量、出口压力基本稳定时，现有证据不足以优先认定气蚀。

## 安全处置与后续核验

1. [HIGH] 【安全门禁最高级指令】立即执行紧急切机停运操作！禁止带病维持运转，防范轴承烧死或介质爆炸事故！（依据：`CRITICAL_BLOCK`）
2. [HIGH] 切断机泵主电源并实施安全挂牌上锁 (LOTO)，通知工艺管网值班长启动备用机泵切换。（依据：`LOTO_PROCEDURE`）

上述为诊断建议；本次运行未连接控制系统，也未实际停机或下发工单。

## 溯源与完整性

- 规则版本：`1.1.0`
- 门禁输入 SHA-256：`f8469ec225640bcc4857667009b526ef8530c31da12733fe50818323b9c8cb6c`
- 裁决、动作与证据链 SHA-256：`0473b0ddbe1a9fee98f29f361905cab65ddf6fb4b679b159696d9e567ab236a2`（不代表整份 Markdown 文件哈希）
- 逻辑交付地址：`dispatch://emergency_shutdown/PUMP-DEMO-BEARING-01/demo-bearing-242b29a2f66e?sha256=0473b0ddbe1a9fee98f29f361905cab65ddf6fb4b679b159696d9e567ab236a2`
- 完整状态档案：`rag_diagnosis_report.json`

- 输入文件：`E:\vscode\CentriPump-PHM\data\manuals\demo_bearing_manual.json`；SHA-256：`639b61807a95903ab517a44fdc4eaa3eedbf16df0de0d603a2aa0106c94d9b1b`

- ENGINEER_TEXT: `engineer_text` — context.user_query
- THRESHOLD: `BEARING_TEMP_DE_TRIP` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- THRESHOLD: `BEARING_TEMP_DE_RAMP_SHARP` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- THRESHOLD: `VIB_DE_TRIP` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- THRESHOLD: `VIB_DE_DOMINANT` — data.threshold_flags @ 2026-11-17T00:00:00~2026-11-17T00:30:00
- MEASUREMENT: `total_points` — data.measurements/overall
- MEASUREMENT: `phase_count` — data.measurements/overall
- MEASUREMENT: `max_temp_de` — data.measurements/overall
- MEASUREMENT: `max_vib_de` — data.measurements/overall
- MEASUREMENT: `max_temp_nde` — data.measurements/overall
- MEASUREMENT: `max_vib_nde` — data.measurements/overall
- MEASUREMENT: `avg_flow` — data.measurements/overall
- MEASUREMENT: `min_press_in` — data.measurements/overall
- MANUAL: `09570545d7d84ec16290dd4e96ce921b#9a0055d80e76c3caa9b922f697bd688a` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `514118170c26589aae072ea1b7f65be1#259936353ac4d6e9c21d4ecc030b1384` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `240cf0c1a889b1ed3af62b5fe25ce243#a612788d22d18d04fbfdb2f46cfdc3cc` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- RULE: `BEARING_TEMP_DE_RAMP_SHARP` — rules/safety_guard.py
- RULE: `BEARING_TEMP_DE_TRIP` — rules/safety_guard.py
- RULE: `RULE_EVIDENCE_CONFLICT` — rules/safety_guard.py
- RULE: `VIB_DE_TRIP` — rules/safety_guard.py
