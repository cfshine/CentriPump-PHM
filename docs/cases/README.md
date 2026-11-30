# 全天 SCADA 数据集、典型案例与维修指南说明

本目录归档 `IS100-80-160` 离心泵（配 `Y160M2-2` 电机）的 24 小时全天 SCADA 数据集、7 万字零基础原理与维修指南说明，以及覆盖 `NOTICE` / `DANGER` 硬性安全提醒、逻辑链隐藏绑定与独立 AI 规则复审的 6 个典型诊断案例 JSON 会话存档（系统不再生成文本报告，正式报告须由工程师复核后手写）。

## 公开数据集对比与构建依据

| 数据集来源 | 核心观测信号 | 缺失字段 | 本项目适配结论 |
| :--- | :--- | :--- | :--- |
| **NLN-EMP / 4TU.ResearchData** | 高频振动加速度、三相电流与电压 | 缺流量、进出口压力、双端轴承温度与稳态标签 | 仅适用频谱算法，无法驱动水力-热-振-电耦合规则 |
| **Zenodo Centrifugal Pump Dataset** | 振动速度、接触温度、出口与大气压 | 缺入口微压/负压 `press_in`、瞬时流量与 ISA-5.1 报警码 | 无法校验 `PAL-103` 汽蚀负压与 `FAL-104` 流量偏离 |
| **Kaggle Industrial Pump Dataset** | 流量、压力、温度、振动、转速 | 量纲不一，缺乏 `IS100-80-160` 额定工作点与 GB 50275 红线时序曲线 | 状态标签与物理演变斜率易失配 |
| **Mendeley Multi-Fault Vibration** | 2–20 kHz 高频动态振动 | 无热过程温升斜率与水力/电气过程量 | 无法验证 `BEARING_TEMP_DE_RAMP_SHARP` 与机电冲突仲裁 |

`scripts/scada_generator.py` 基于 `IS100-80-160` 额定基准（`100 m³/h`、`0.312 MPa`）与 `rules/thresholds.py` 唯一阈值构建 `full_day` 24 小时连续班次场景，确保状态机、报警码与物理斜率严格自洽。

## 24 小时全天数据集字段字典

数据集保存于 `data/sample_inputs/full_day_2026-09-15_scada.csv`（17,280 条，5 秒等间隔，`2026-09-15T00:00:00` 至 `23:59:55`，种子 `20260915`），并同步写入 `data/scada.db` 表 `scada_telemetry`。状态分布：`NORMAL` 12,495 条、`WARNING` 1,655 条、`TRIP_SHUTDOWN` 1,680 条、`DEGRADING` 1,030 条、`CRITICAL_CAVITATION` 420 条。

| 列名 | 物理含义 | 额定与正常绿区 | 预警与停机红线 |
| :--- | :--- | :--- | :--- |
| `timestamp` | UTC ISO 时间戳 | 5s 等间隔连续 | — |
| `device_id` | 设备资产位号 | `PUMP-IS100-80-160-01` | — |
| `flow_rate` | 瞬时输送流量 (`m³/h`) | 额定 `100.0`（`91.0–109.0`） | 低报 `< 85.0`（`FAL-104`），偏离 `> 15%` |
| `press_out` | 泵出口压力 (`MPa`) | 额定 `0.312`（`0.290–0.334`） | 偏离 `> 20%`（`PRESS_OUT_DEV`） |
| `press_in` | 泵入口压力 (`MPa`) | 额定 `0.020`（`-0.020–+0.050`） | 预警 `< -0.040`（`PAL-103`），停机 `≤ -0.055` |
| `temp_de` | 驱动端轴承温度 (`℃`) | 额定 `45.0`（`35.0–65.0`） | 预警 `≥ 70.0`（`TAH-101`），停机 `≥ 80.0`（`TAHH-101`） |
| `temp_nde` | 非驱动端轴承温度 (`℃`) | 额定 `43.0`（`35.0–65.0`） | 预警 `≥ 70.0`，停机 `≥ 80.0` |
| `vib_rms_de` | 驱动端振动 RMS (`mm/s`) | 额定 `1.45`（`0.50–2.80`） | 预警 `> 3.50`（`VAH-102`），停机 `> 4.50`（`VAHH-102`） |
| `vib_rms_nde` | 非驱动端振动 RMS (`mm/s`) | 额定 `1.35`（`0.50–2.80`） | 预警 `> 3.50`，停机 `> 4.50` |
| `motor_current` | 电机三相电流 (`A`) | 额定 `22.5`（`18.0–26.0`） | 欠载 `< 16.0`（`IAL-105`），过载 `≥ 29.0`（`IAH-106`） |
| `operating_state` | 运行状态标签 | `NORMAL` / `DEGRADING` / `WARNING` 等 | 由真实测点与报警反推 |
| `alarm_code` | ISA-5.1 报警码 | 无报警为 `NONE` | 多码以 `;` 连接 |

## 全天 19 阶段工况时间线

| 序号 | 时间窗口 | 时长 | 状态阶段 | 物理与告警特征 |
|---:|---|---:|---|---|
| 1 | `00:00:00–04:00:00` | 4h | `NORMAL` | 夜间稳态基线（流量 ~100 m³/h、DE ~45℃、振 ~1.45 mm/s） |
| 2 | `04:00:00–04:15:00` | 15m | `DEGRADING` | 吸入滤网渐堵，流量降至 86 m³/h，入口压降至 -0.032 MPa |
| 3 | `04:15:00–04:50:00` | 35m | `CRITICAL_CAVITATION` | 滤网堵塞伴初生汽蚀波动（`PAL-103` + `FAL-104`，`CV ≥ 12%`） |
| 4 | `04:50:00–05:00:00` | 10m | `WARNING` | 在线切换双联滤网并高点排气恢复 |
| 5 | `05:00:00–09:30:00` | 4.5h | `NORMAL` | 早班稳态运行 |
| 6 | `09:30:00–10:00:00` | 30m | `DEGRADING` | 驱动端轴承缺脂早期温升（45.5 → 67.5℃） |
| 7 | `10:00:00–10:10:00` | 10m | `WARNING` | 干磨破红线（`temp_de` 86.5℃，`vib_rms_de` 5.35 mm/s） |
| 8 | `10:10:00–10:10:20` | 20s | `TRIP_SHUTDOWN` | 保护联锁跳机瞬态 |
| 9 | `10:10:20–12:30:00` | 2h19m40s | `TRIP_SHUTDOWN` | LOTO 挂牌上锁冷却与更换轴承 |
| 10 | `12:30:00–13:00:00` | 30m | `NORMAL` | 检修后灌泵启动建压过渡 |
| 11 | `13:00:00–15:00:00` | 2h | `NORMAL` | 午间稳态运行 |
| 12 | `15:00:00–15:10:00` | 10m | `DEGRADING` | 叶轮口环异物擦碰早期，电流升至 27.8 A |
| 13 | `15:10:00–15:35:00` | 25m | `WARNING` | 口环卡阻致电机过载（29.8→31.6 A）伴低流量（76→73.5 m³/h） |
| 14 | `15:35:00–15:45:00` | 10m | `WARNING` | 反冲洗排渣恢复过渡 |
| 15 | `15:45:00–19:00:00` | 3h15m | `NORMAL` | 傍晚稳态运行 |
| 16 | `19:00:00–19:30:00` | 30m | `DEGRADING` | 机械密封初期磨损 |
| 17 | `19:30:00–20:30:00` | 1h | `WARNING` | 机封泄漏致流量（83→77.5 m³/h）与压头（0.252→0.232 MPa）偏离 |
| 18 | `20:30:00–21:00:00` | 30m | `WARNING` | 调整冲洗及压盖恢复过渡 |
| 19 | `21:00:00–24:00:00` | 3h | `NORMAL` | 夜班稳态收尾 |

## 7 万字原理与维修指南分篇结构

`data/manuals/industrial_centrifugal_pump_guide.md` 共 **70,672** 纯汉字，切分为 **489** 个结构化片段写入 Chroma `knowledge_base`：

1. **第一篇**：离心泵工作原理、气缚与汽蚀辨识、铭牌参数、20 个核心零件、DE/NDE 方位与性能曲线。
2. **第二篇**：五步现场巡检法、SCADA 9 大测点、绿区/红线规则码、基线放行与断连复勘规程。
3. **第三篇**：快速故障树与八大典型故障（干磨、汽蚀、机封泄漏、不对中、口环内漏、机电冲突、水锤、跨模态冲突）。
4. **第四篇**：十大安全禁令、LOTO 九步法与卡尺/千分尺/百分表/塞尺/拉马/扭力扳手/感应加热器读数教学。
5. **第五篇**：`IS100-80-160` 后拉式 12 步标准解体、清洗探伤与四联精密测量 SOP。
6. **第六篇**：滚动轴承 DB 配对、6 类失效形貌鉴别、105℃ 感应热装与油/脂润滑规程。
7. **第七篇**：机械密封与盘根结构、EPDM 禁矿物油准则、10 步防损压装、45° 错角切口与冲洗维护。
8. **第八篇**：口环修复与 G6.3 动平衡、软脚消除、双百分表找正手算算例、无应力配管与电机绝缘联检。
9. **第九篇**：开车前 15 项检查、灌泵排气、点动试转向、缓开出口阀、分级试车验收与五级 PM 维护。
10. **第十篇**：20 类症状速查表、公差力矩速查表、6 个现场抢修复盘实录与三十大禁忌。

## 6 个典型案例实测会话存档矩阵

输入文件位于 `data/sample_inputs/cases/`，由 `scripts/run_typical_cases.py --multimodal` 驱动全链路智能助理（DeepSeek 工具调用逻辑链 + 多模态视觉 + 493 块 Chroma 向量 RAG + 确定性硬性安全提醒 + 独立 AI 规则复审）实测产出纯 JSON 会话存档：

| 案例输入 | 诊断窗口 | 采样点 | 归因参考模式 | 安全提醒 (`popup`) | 逻辑节点 (绑定数) | 规则复审 | 规程命中 | 会话存档 |
|---|---|---:|---|---|---|---|---|---|
| `case_01_normal_baseline.json` | `00:00–01:00` | 721 | `NORMAL` | `NOTICE` (`False`) | `12 (34)` | `ALIGNED` | `HIT(12)` | [case_01_normal_baseline_archive.json](case_01_normal_baseline_archive.json) |
| `case_02_suction_clog_cavitation.json` | `04:00–05:00` | 721 | `CAVITATION` | `NOTICE` (`False`) | `10 (26)` | `ALIGNED` | `HIT(11)` | [case_02_suction_clog_cavitation_archive.json](case_02_suction_clog_cavitation_archive.json) |
| `case_03_bearing_dry_trip.json` | `09:30–10:20` | 601 | `BEARING_DEGRADATION` | `DANGER` (`True`) | `9 (27)` | `ALIGNED` | `HIT(11)` | [case_03_bearing_dry_trip_archive.json](case_03_bearing_dry_trip_archive.json) |
| `case_04_impeller_rub_overload.json` | `15:00–15:40` | 481 | `MOTOR_OVERLOAD` | `DANGER` (`True`) | `14 (37)` | `ALIGNED` | `HIT(11)` | [case_04_impeller_rub_overload_archive.json](case_04_impeller_rub_overload_archive.json) |
| `case_05_seal_leak_hydraulic_drift.json` | `19:00–20:30` | 1081 | `SEAL_LEAK` | `NOTICE` (`False`) | `10 (37)` | `ALIGNED` | `HIT(12)` | [case_05_seal_leak_hydraulic_drift_archive.json](case_05_seal_leak_hydraulic_drift_archive.json) |
| `case_06_sensor_dropout_insufficient.json` | `09-16 00:00–00:30` | 0 | `INSUFFICIENT_EVIDENCE` | `NOTICE` (`False`) | `8 (18)` | `ALIGNED` | `HIT(7)` | [case_06_sensor_dropout_insufficient_archive.json](case_06_sensor_dropout_insufficient_archive.json) |

Case 03 与 Case 04 自动触发红色高危安全弹窗提醒（`DANGER` + `popup_required=True`）；Case 05 在 `--multimodal` 下挂载 `data/sample_inputs/vision/leak_close.png` 检出机械密封渗漏缺陷并绑定 37 处上游依据；Case 06 在无采样、无图片输入下仍通过逻辑链工具输出 8 条带 18 处绑定的现场复勘与排障步骤清单。
