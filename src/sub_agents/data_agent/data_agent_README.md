# Data Agent 子模块规范

负责从 SQLite 或本地 CSV 拉取指定设备与时间窗的 SCADA 时序遥测，完成状态分段统计、确定性阈值规则判定与可选 LLM 现象描述。

## 1. 模块分层与调用链

`orchestrator.data_node → run_data_agent(state) → fetch → analyze → summarize → {"data": DataState}`

| 文件 | 职责 |
| :--- | :--- |
| `data_graph.py` | 构建 `DataAgentState` 私有三节点线性子图并映射输出 |
| `data_nodes.py` | 采样快照归档、分段指标组装、在线语义化及证据白名单过滤 |
| `data_tools.py` | SQLite 闭区间查询；CSV 12 列完整性、有限值与重复时间戳校验 |
| `repository.py` | `scada_telemetry` SQLAlchemy ORM 模型与索引定义 |
| `analyzer.py` | 分段指标计算与 `rules/thresholds.py` 确定性规则判定 |
| `timeseries_tools.py` | 线性回归斜率、变异系数 `CV`、1 分钟温升急剧起点检测及提示词格式化 |

## 2. 输入输出与降级契约

- **数据源选择**：`telemetry_uri` 非空时读取本地 CSV，为空时查询 `DATABASE_PATH`（默认 `data/scada.db`）。`fetch` 先将原始记录写入不可变 `diagnosis_artifacts`，恢复重入时直接读取同一快照。
- **数据质量四态**：覆盖率 `>= 90%` 为 `OK`，`< 90%` 为 `PARTIAL`，无窗口或无记录为 `EMPTY`，读取校验异常为 `FAILED`。
- **统计与语义解耦**：`summarize` 调用大模型生成现象描述失败时，完整保留已算出的 `measurements`、`segments` 与 `threshold_flags`，仅置 `semantic_status="FAILED"` 并由汇聚节点记入 `data_summary` 降级。

验证命令：`.venv/Scripts/python.exe -m pytest tests/test_demo_pipeline.py tests/test_sqlite_database.py -q`。
