# 离心泵诊断报告

- 诊断编号：`demo-bearing-827b7e348e73`
- 设备：`PUMP-DEMO-BEARING-01`
- 数据窗口：2026-11-17T00:00:00 ～ 2026-11-17T00:30:00（UTC，无偏移输入按 UTC 解释）
- 报告生成时间：2026-11-17T15:50:54（运行环境本地时间）
- 运行模式：`online`

## 结论

安全裁决：**BLOCK**；风险等级：**CRITICAL**。
故障模式：`BEARING_DEGRADATION`。

故障模式是基于现有证据的候选判断，润滑失效、疲劳损伤等具体根因仍须停机检查确认。

## 输入与执行情况

工程师描述：合成演示：驱动端轴承逐渐发热并伴随振动升高，请排查。附演示图片，仅供证据分析，不是现场实时测量。

| 环节 | 结果 |
|---|---|
| 工程师文本 | RECORDED |
| 时序分析 | OK，361 点； |
| 视觉分析 | DEFECT_FOUND；[图1] thermal_bearing.png 这是一张离心泵机组的红外热像图，画面从左到右依次为泵体（蜗壳与进出口法兰）、泵与电机之间的轴承箱/联轴器护罩区域、以及带散热筋的电动机，整体安装在钢制底座上。右侧有温度色标，量程 20 ℃ 至 95 ℃。画面中央的轴承箱部位呈橙红色，是全场最热区域，其上叠加了十字光标与读数「78.4」。泵体、底座与背景管道呈蓝绿色，温度明显低于轴承箱。电机机身呈黄绿色，顶部接线盒偏绿。 本图未核验：画面为红外热像，无法看到泄漏、油迹、裂纹、锈蚀等可见光外观特征；光标读数 78.4 的单位未直接显示，仅按色标推断为 ℃；未标注发射率、环境温度、测量距离等热像参数，读数未经核验；铭牌文字、表计刻度在该热像图中不可辨识；仅单帧静态图像，无温度随时间变化趋势；OCR 未生效（未安装 pytesseract（pip install pytesseract））：本图未经文字提取，结论全部来自视觉模型  未核验汇总： - [图1] thermal_bearing.png：画面为红外热像，无法看到泄漏、油迹、裂纹、锈蚀等可见光外观特征；光标读数 78.4 的单位未直接显示，仅按色标推断为 ℃；未标注发射率、环境温度、测量距离等热像参数，读数未经核验；铭牌文字、表计刻度在该热像图中不可辨识；仅单帧静态图像，无温度随时间变化趋势；OCR 未生效（未安装 pytesseract（pip install pytesseract））：本图未经文字提取，结论全部来自视觉模型 |
| 规程检索 | HIT，4 条 |
| 综合归因 | 驱动端温度自 00:05:00 起由 48.0 ℃ 平稳段转为持续爬升（斜率约 1.5 ℃/min，最高 85.5 ℃，超项目停机线 80 ℃），同时驱动端振动由 1.5 mm/s 升至 5.25 mm/s（超停机线 4.5 mm/s），而非驱动端温度 45.0 ℃、振动 1.4 mm/s 全程平稳，符合手册"驱动端温振同向上升、非驱动端稳定"的候选故障指向，故将轴承及其润滑系统异常列为首选候选。热像图显示轴承箱为全场最热区域，方向一致但为单帧、参数未核验，仅作辅助。按手册要求，不能据此断言具体损伤、干摩擦或润滑脂耗尽，需隔离冷却后核验传感器、润滑油脂、游隙与磨损证据。 |

数据描述状态：OK；归因方式：llm。
手册通道：rag；生成状态：OK；检索轮数：1；已重排：True；已审阅：False。

本次使用组员向量 RAG；片段分数为召回余弦分，重排分单独保存。

Embedding：`BAAI/bge-small-zh-v1.5`；重排模型：`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`。

本报告不能替代正式设备手册与现场审核；自制案例只用于集成验证。

### 待核验项与解释限制

- 报警码 TAHH-101 的定义未在 rule_catalog 中给出，其含义与联锁逻辑未知；窗口内未发生停机不等于联锁失效，本系统不是控制系统，不作此类推断。
- 红外热像为单帧静态图像，未标注发射率、环境温度、测量距离，光标读数 78.4 的单位仅按色标推断，未经核验；表面热像温度与轴承测点温度口径不同，不能直接互证或互否。
- OCR 未生效，图中铭牌与表计刻度不可辨识；热像无法观察泄漏、油迹、裂纹、锈蚀等可见光特征。
- 驱动端温度与振动传感器及其安装状态尚未核验，测点因素（如传感器漂移、安装松动）未排除。
- 缺少振动频谱、相位与包络数据，无法区分轴承损伤、不平衡、不对中或松动等具体机理。
- 缺少检修记录、润滑记录、轴承游隙与磨损检查结果，无法确认具体损伤形式（含干摩擦、润滑脂耗尽等）。
- 入口压力 0.02 MPa 为项目额定值，本次仅记录最小值，缺少吸入侧液位、过滤器压差与 NPSH 现场核验记录。
- 用户说明为合成演示描述与演示图片，非现场实时测量；手册为软件集成测试用演示资料，非厂家手册或正式运维规程，阈值与判据需以现场批准规程为准。
- 竞争假设（气蚀、密封泄漏、电机过载、水力不平衡）均未通过现场核验排除，仅依据现有测量判定为证据不足。

时序来源：`sqlite.scada_telemetry`

## 数据现象描述

原始采样快照：`78e37b9c39130353bd7e9b9a724db6b655b22f5c10094987feeb77c793fdd710`；检索快照：`0e6b11b165ab65ae4489def88ba6c7ad2f6b5ada144a7ffa41efe4398f053c4c`。

- [TREND] 00:05:00 起驱动端温度由平稳转为持续爬升，斜率约 1.5 ℃/min，窗口内最高达 85.5 ℃，而此前 NORMAL 段维持在 48.0 ℃ 且斜率为 0。（证据：slope_temp_de, max_temp_de）
- [THRESHOLD] 驱动端温度越过停机线，命中 BEARING_TEMP_DE_TRIP；同时段命中 BEARING_TEMP_DE_RAMP_SHARP（急剧恶化），约自 00:05:55 开始。（证据：BEARING_TEMP_DE_TRIP, BEARING_TEMP_DE_RAMP_SHARP, max_temp_de）
- [TREND] 驱动端振动同步由 1.5 mm/s 起持续上升，斜率约 0.15 mm/s/min，窗口内最高 5.25 mm/s，并越过国标停机线（VIB_DE_TRIP）。（证据：max_vib_de, VIB_DE_TRIP）
- [CORRELATION] 驱动端温度与驱动端振动在 00:05:00 之后同向上升，而非驱动端温度（最高 45.0 ℃）与振动（最高 1.4 mm/s）全程保持平稳，驱动端振动显著高于非驱动端（VIB_DE_DOMINANT）。（证据：slope_temp_de, max_vib_de, VIB_DE_DOMINANT）
- [ALARM] 窗口内出现过报警码 TAHH-101，与驱动端温度越限时段重合；窗口结束时设备状态由 NORMAL 转为 DEGRADING，未发生停机。（证据：max_temp_de）
- [OTHER] 流量（均值约 100 m³/h，CV 0.35%）、出口压力（0.312 MPa）与电机电流（22.5 A）全程基本无变化。（证据：avg_flow, cv_flow_peak）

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

### 09570545d7d84ec16290dd4e96ce921b / 9a0055d80e76c3caa9b922f697bd688a

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.727；重排分：0.9287200570106506。

## 驱动端轴承温振异常的排查
驱动端轴承温度持续上升并伴随驱动端振动同步升高，应将轴承及其润滑系统异常列为候选故障。非驱动端温振稳定时，可优先核验驱动端测点和轴承部位；不能仅据此断言具体损伤、干摩擦或润滑脂耗尽。
本案例引用项目阈值：轴承温度预警为70℃、停机线为80℃；振动预警为3.5mm/s、停机线为4.5mm/s。达到停机线或急剧恶化判据时，应按现场批准规程停机、隔离并防止意外启动。
现场工程师应在隔离并确认冷却后核验传感器和安装状态，检查润滑油脂、轴承游隙及磨损证据。需要补充检修记录、润滑记录和现场测量。复测温振并完成责任工程师审核后，方可按现场规程决定是否恢复运行。

### 240cf0c1a889b1ed3af62b5fe25ce243 / a612788d22d18d04fbfdb2f46cfdc3cc

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.644；重排分：0.6730929613113403。

## 水力与气蚀的对照排查
入口压力降低并出现流量或出口压力显著波动时，应核验吸入管路、液位和过滤器。单纯驱动端温振升高而入口压力、流量、出口压力基本稳定时，现有证据不足以优先认定气蚀。

### 514118170c26589aae072ea1b7f65be1 / 259936353ac4d6e9c21d4ecc030b1384

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.653；重排分：0.07180240750312805。

# 自制离心泵诊断演示手册
本资料仅用于软件集成测试，不是厂家手册或正式运维规程。

### f5851398d2fbe6ac7e3f825ca8e6db76 / 147092e1add453ab6c425047a98840d6

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.391；重排分：0.00024088573991321027。

## 密封泄漏的对照排查
需要现场照片或可核验的泄漏观测才能提出密封泄漏假设。未提供照片不等于密封完好；不能从没有视觉输入推断存在或不存在泄漏。

## 安全处置与后续核验

1. [HIGH] 【安全门禁最高级指令】立即执行紧急切机停运操作！禁止带病维持运转，防范轴承烧死或介质爆炸事故！（依据：`CRITICAL_BLOCK`）
2. [HIGH] 切断机泵主电源并实施安全挂牌上锁 (LOTO)，通知工艺管网值班长启动备用机泵切换。（依据：`LOTO_PROCEDURE`）

上述为诊断建议；本次运行未连接控制系统，也未实际停机或下发工单。

## 溯源与完整性

- 规则版本：`1.1.0`
- 门禁输入 SHA-256：`f0ede511135ed4117037469280aeb694fb80fd987bd1b432fe0f19da77828090`
- 裁决、动作与证据链 SHA-256：`c28f9f788f82564fad120f05c387bb1a1c41d53248d66c049f9fe38677464739`（不代表整份 Markdown 文件哈希）
- 逻辑交付地址：`dispatch://emergency_shutdown/PUMP-DEMO-BEARING-01/demo-bearing-827b7e348e73?sha256=c28f9f788f82564fad120f05c387bb1a1c41d53248d66c049f9fe38677464739`
- 完整状态档案：`state_flow_report.json`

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
- VISION: `demo-image-0` — 泵与电机之间的轴承箱（画面中央，带十字光标处）
- MANUAL: `09570545d7d84ec16290dd4e96ce921b#9a0055d80e76c3caa9b922f697bd688a` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `240cf0c1a889b1ed3af62b5fe25ce243#a612788d22d18d04fbfdb2f46cfdc3cc` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `514118170c26589aae072ea1b7f65be1#259936353ac4d6e9c21d4ecc030b1384` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `f5851398d2fbe6ac7e3f825ca8e6db76#147092e1add453ab6c425047a98840d6` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- OTHER: `78e37b9c39130353bd7e9b9a724db6b655b22f5c10094987feeb77c793fdd710` — SQLite diagnosis_artifacts
- OTHER: `0e6b11b165ab65ae4489def88ba6c7ad2f6b5ada144a7ffa41efe4398f053c4c` — SQLite diagnosis_artifacts
- OTHER: `f30c845c7575aad368be69ffdc50a03d0b5ce7060d70c3a39c236adbff1af9d8` — SQLite diagnosis_artifacts
- RULE: `BEARING_TEMP_DE_RAMP_SHARP` — rules/safety_guard.py
- RULE: `BEARING_TEMP_DE_TRIP` — rules/safety_guard.py
- RULE: `VIB_DE_TRIP` — rules/safety_guard.py
