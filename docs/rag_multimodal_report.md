# 离心泵诊断报告

- 诊断编号：`demo-bearing-abed9eeca15f`
- 设备：`PUMP-DEMO-BEARING-01`
- 数据窗口：2026-11-17T00:00:00 ～ 2026-11-17T00:30:00（UTC，无偏移输入按 UTC 解释）
- 报告生成时间：2026-11-17T12:17:31（运行环境本地时间）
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
| 视觉分析 | DEFECT_FOUND；[图1] thermal_bearing.png 这是一张离心泵机组的红外热像图，画面从左到右依次为泵体（蜗壳与进出口法兰）、泵与电机之间的轴承箱/联轴器护罩区域、以及带散热筋的电动机，整体安装在钢制底座上。右侧有温度色标，范围 20 ℃ 至 95 ℃。画面中央偏左的轴承箱位置有一个十字光标，旁边标注读数 78.4。该轴承箱区域在热像中呈橙红至黄色，是画面中温度最高的部位；电机机身呈黄绿色，泵体与底座呈蓝绿色至深蓝色。 本图未核验：本图为红外热像，无可见光细节，无法判断是否存在渗漏、油污、裂纹、锈蚀等外观缺陷；仅有一个光标读数（78.4），其余部位温度只能按色标颜色粗略估计，未逐点核验；无法确认光标读数对应的具体测点名称（轴承位、油位或壳体表面）；无 OCR 结果，铭牌与屏显文字均不可读；未提供环境温度、负载工况与历史温度基线，无法判断该读数相对正常水平的高低；OCR 未生效（未安装 pytesseract（pip install pytesseract））：本图未经文字提取，结论全部来自视觉模型  未核验汇总： - [图1] thermal_bearing.png：本图为红外热像，无可见光细节，无法判断是否存在渗漏、油污、裂纹、锈蚀等外观缺陷；仅有一个光标读数（78.4），其余部位温度只能按色标颜色粗略估计，未逐点核验；无法确认光标读数对应的具体测点名称（轴承位、油位或壳体表面）；无 OCR 结果，铭牌与屏显文字均不可读；未提供环境温度、负载工况与历史温度基线，无法判断该读数相对正常水平的高低；OCR 未生效（未安装 pytesseract（pip install pytesseract））：本图未经文字提取，结论全部来自视觉模型 |
| 规程检索 | HIT，3 条 |
| 综合归因 | 驱动端温度自 00:05:00 起单调爬升（斜率约 1.5 ℃/min，末值 85.5 ℃，超 TEMP_TRIP_C=80），同时驱动端振动同步上升至 5.25 mm/s（超 VIB_TRIP_MM_S=4.5），而非驱动端温度 45 ℃、振动 1.4 mm/s 全程平稳，符合手册“驱动端温振同步升高、非驱动端稳定→优先核验驱动端轴承及润滑系统”的候选模式。热像显示轴承箱为画面最高温部位（光标 78.4），方向一致但口径未核验。手册明确不得据此断言具体损伤、干摩擦或润滑脂耗尽，故仅列为候选故障模式，置信度中等。 |

数据描述状态：OK；归因方式：llm。
手册通道：rag；生成状态：OK；检索轮数：1；已重排：True；已审阅：False。

本次使用组员向量 RAG；片段分数为召回余弦分，重排分单独保存。

Embedding：`BAAI/bge-small-zh-v1.5`；重排模型：`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`。

本报告不能替代正式设备手册与现场审核；自制案例只用于集成验证。

### 执行问题与降级

- manual: 检索或规程提炼存在降级

未覆盖的检索问题：

- 报警码 TAHH-101 的含义、触发条件与处理措施是什么

### 待核验项与解释限制

- 报警码 TAHH-101 的定义未知：检索被拒（refused_queries），无报警码字典可查，不能据此推断具体保护逻辑或联锁动作。
- 窗口内未发生停机，但本系统不是控制系统，无停机事实不等于联锁失效，也不构成对保护动作的评价。
- 热像图仅一个光标读数 78.4，测点名称（轴承位/油位/壳体表面）未确认，无环境温度、负载工况与历史基线；与轴承测点温度 85.5 ℃ 属不同测量口径，未经口径核对不作为冲突，也不作为独立确认。
- 热像图无可见光细节、OCR 未生效，无法核验渗漏、油污、裂纹、锈蚀等外观缺陷。
- 驱动端温度/振动斜率、流量 CV、出口压力与电机电流均来自描述性文本，未提供逐点测量序列，无法独立复算斜率与离散度。
- 传感器与安装状态尚未核验，温振异常不能直接证明具体损伤或干摩擦，仅作为待核验的故障模式。
- 缺少检修记录、润滑记录、振动频谱与相位数据，竞争假设（不平衡、不对中、润滑失效）未排除。
- 手册为演示资料（非厂家手册或正式运维规程），且检索/规程提炼存在降级（issues: manual 降级），阈值与判据须以现场批准规程为准。
- 用户说明为合成演示描述与演示图片，非现场实时测量。

时序来源：`sqlite.scada_telemetry`

## 数据现象描述

- [TREND] 00:05:00 起驱动端温度由 48 ℃ 持续单调爬升，斜率约 1.5 ℃/min，至窗口末达到 85.5 ℃。（证据：slope_temp_de, max_temp_de）
- [THRESHOLD] 驱动端温度越过停机线，命中 BEARING_TEMP_DE_TRIP；同时段判定为急剧恶化（BEARING_TEMP_DE_RAMP_SHARP），约自 00:05:55 开始。（证据：BEARING_TEMP_DE_TRIP, BEARING_TEMP_DE_RAMP_SHARP, max_temp_de）
- [TREND] 驱动端振动同步上升，斜率约 0.15 mm/s/min，峰值 5.25 mm/s，越过国标停机线（VIB_DE_TRIP）。（证据：max_vib_de, VIB_DE_TRIP）
- [CORRELATION] 驱动端温度与振动在 00:05:00 后同向上升，而非驱动端温度（最高 45 ℃）与振动（最高 1.4 mm/s）全程保持平稳，驱动端振动显著高于非驱动端（VIB_DE_DOMINANT）。（证据：max_temp_de, max_vib_de, VIB_DE_DOMINANT）
- [OTHER] 流量（均值约 100 m³/h，CV 0.35%）、出口压力（0.312 MPa）与电机电流（22.5 A）全程基本不变，窗口内未发生停机。（证据：avg_flow, cv_flow_peak）
- [ALARM] 窗口内出现过报警码 TAHH-101，与驱动端温度越限时段重合。（证据：BEARING_TEMP_DE_TRIP）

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
- 流程存在降级步骤：manual

## 规程证据

### 09570545d7d84ec16290dd4e96ce921b / 9a0055d80e76c3caa9b922f697bd688a

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.813；重排分：0.9971824884414673。

## 驱动端轴承温振异常的排查
驱动端轴承温度持续上升并伴随驱动端振动同步升高，应将轴承及其润滑系统异常列为候选故障。非驱动端温振稳定时，可优先核验驱动端测点和轴承部位；不能仅据此断言具体损伤、干摩擦或润滑脂耗尽。
本案例引用项目阈值：轴承温度预警为70℃、停机线为80℃；振动预警为3.5mm/s、停机线为4.5mm/s。达到停机线或急剧恶化判据时，应按现场批准规程停机、隔离并防止意外启动。
现场工程师应在隔离并确认冷却后核验传感器和安装状态，检查润滑油脂、轴承游隙及磨损证据。需要补充检修记录、润滑记录和现场测量。复测温振并完成责任工程师审核后，方可按现场规程决定是否恢复运行。

### 240cf0c1a889b1ed3af62b5fe25ce243 / a612788d22d18d04fbfdb2f46cfdc3cc

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.529；重排分：0.23867225646972656。

## 水力与气蚀的对照排查
入口压力降低并出现流量或出口压力显著波动时，应核验吸入管路、液位和过滤器。单纯驱动端温振升高而入口压力、流量、出口压力基本稳定时，现有证据不足以优先认定气蚀。

### 514118170c26589aae072ea1b7f65be1 / 259936353ac4d6e9c21d4ecc030b1384

位置：E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md；检索方式：DENSE；召回余弦分：0.607；重排分：0.04008711129426956。

# 自制离心泵诊断演示手册
本资料仅用于软件集成测试，不是厂家手册或正式运维规程。

## 安全处置与后续核验

1. [HIGH] 【安全门禁最高级指令】立即执行紧急切机停运操作！禁止带病维持运转，防范轴承烧死或介质爆炸事故！（依据：`CRITICAL_BLOCK`）
2. [HIGH] 切断机泵主电源并实施安全挂牌上锁 (LOTO)，通知工艺管网值班长启动备用机泵切换。（依据：`LOTO_PROCEDURE`）

上述为诊断建议；本次运行未连接控制系统，也未实际停机或下发工单。

## 溯源与完整性

- 规则版本：`1.1.0`
- 门禁输入 SHA-256：`209e930b177ee5cc25bdfd550097875421e480b3e3a7871d08b68492233086d5`
- 裁决、动作与证据链 SHA-256：`cf1425ee445cfcb3666cfec060c25afd283abcd46c00af991774bda6429192df`（不代表整份 Markdown 文件哈希）
- 逻辑交付地址：`dispatch://emergency_shutdown/PUMP-DEMO-BEARING-01/demo-bearing-abed9eeca15f?sha256=cf1425ee445cfcb3666cfec060c25afd283abcd46c00af991774bda6429192df`
- 完整状态档案：`rag_multimodal_report.json`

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
- VISION: `demo-image-0` — 泵与电机之间的轴承箱（十字光标处）
- MANUAL: `09570545d7d84ec16290dd4e96ce921b#9a0055d80e76c3caa9b922f697bd688a` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `240cf0c1a889b1ed3af62b5fe25ce243#a612788d22d18d04fbfdb2f46cfdc3cc` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- MANUAL: `514118170c26589aae072ea1b7f65be1#259936353ac4d6e9c21d4ecc030b1384` — E:\vscode\CentriPump-PHM\data\manuals\demo_rag_manual.md
- RULE: `BEARING_TEMP_DE_RAMP_SHARP` — rules/safety_guard.py
- RULE: `BEARING_TEMP_DE_TRIP` — rules/safety_guard.py
- RULE: `RULE_DEGRADED_WORKFLOW_GUARD` — rules/safety_guard.py
- RULE: `VIB_DE_TRIP` — rules/safety_guard.py
