# Data Agent：当前接口

核实日期：2026-11-17。主流程已接入，支持 SQLite/CSV 和在线/离线数据描述。

## 调用链

`orchestrator.data_node → run_data_agent(state) → fetch → analyze → summarize → {"data": DataState}`。
子图使用 DataRequest / DataAgentState / DataAgentOutput 私有契约，适配入口只把 data 区域返回给主图。
主节点对非 PENDING 的 data 直接复用，包含 FAILED/EMPTY；重试前需要显式重置状态。

| 文件 | 实际职责 |
|---|---|
| data_graph.py | 线性子图构建、模块级单例和 run_data_agent 适配 |
| data_nodes.py | 解包输入、组织统计/模型调用、映射公共 State |
| data_tools.py | 按设备和闭区间查 SQLite 或读取并校验 CSV |
| repository.py | scada_telemetry ORM；SQLite 主键适配，两个普通索引 |
| analyzer.py | 连续运行状态分段统计、异常规则判定 |
| timeseries_tools.py | 斜率、CV、滑窗、温升起点、报警整理和材料渲染；文件名不代表已实现所有频谱分析 |

## 输入和处理

主图包装节点从 context 提取 request：device_id、start_time、end_time、trace_id、telemetry_uri、analysis_mode。
telemetry_uri 非空时是本地 CSV，空时访问 data/scada.db（可用 DATABASE_PATH 改位置）。
无时间窗口或无记录返回 EMPTY；主图通常会先补齐时间窗口。
CSV 检查必需列、数值有限性、同设备重复时间戳；SQLite 表没有设备时间唯一约束。

原始记录含 timestamp、device_id、flow_rate、press_out、press_in、temp_de、temp_nde、
vib_rms_de、vib_rms_nde、motor_current、operating_state、alarm_code。
先按时间排序，再按 operating_state 变化分段；规则依赖物理指标，阈值统一在 rules/thresholds.py。
覆盖率按窗口和 5 秒采样期计算，低于项目阈值记 PARTIAL；不等于已校验所有传感器质量。

## 输出

DataState 保存 telemetry_ref、quality、measurements、segments、threshold_flags、alarms、descriptions。
原始 DataFrame 不进入 State。Measurement 均带名称、值、单位、窗口及 overall/phase:n 分段身份。
报警 effective/last/all 来自原始记录，不从用户入参臆造报警。

summarize：offline 使用规则模板；online 使用 data_agent.yaml 和 DeepSeek，要求
SemanticizeOutput.descriptions。模型负责描述现象，证据标识经白名单过滤，不负责安全裁决。
模型描述失败保留统计和规则结果，以 semantic_status=FAILED/semantic_error 记录；汇聚节点写入 data_summary 降级。

## 运行与验证

在项目根执行 python scripts/run_demo.py；增加 --online 可真实调用模型，--source csv 可直接取 CSV。
本次 SQLite + DeepSeek 案例：361 点、85.5℃、5.25 mm/s、6 条在线描述，最终 BLOCK / CRITICAL。
历史报告见 docs/sqlite_deepseek_report.md；最新接入 RAG 与模型归因的报告见 docs/rag_multimodal_report.md。

当前相关测试：test_demo_pipeline.py、test_sqlite_database.py 和公共 State/门禁测试。
旧文档提到的 test_pipeline.py、test_step2_contract.py 不在当前仓库，已移除相应命令和通过数量。

fetch 将原始采样写入不可变业务 artifact；后续节点从引用读取同一快照，防止恢复时重新查询变化数据。
阶段审计和恢复验证见 docs/state_flow.md；子图不单独创建 Saver。
