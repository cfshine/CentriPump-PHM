# CentriPump-PHM

离心泵诊断原型。LangGraph 编排多源证据分析，确定性安全门禁输出裁决，最终导出报告。
本说明按 2026-11-17 的源码和本机验证结果整理；计划能力与实际调用分开说明。

## 当前实现

| 能力 | 当前情况 |
|---|---|
| 主流程 | 固定拓扑，工程师文本、时序、视觉三路并行，等待全部结束后继续 |
| 时序 | SQLite / CSV → 确定性统计和规则 → DeepSeek 描述或离线模板 |
| 视觉 | 有独立 OCR + 视觉模型管道并已接入节点；本次案例没有图片，未验证真实图像调用 |
| 手册 | 主图用本地 JSON 关键词检索，或未指定文件时走硬编码规程分支 |
| 组员 RAG | 已合入：文档预处理、Chroma 向量召回、重排、重写和检索审阅；尚未接入主图，当前环境也有阻塞 |
| 综合归因 | `nodes.py` 中的规则分支，未调用 LLM |
| 安全门禁 | Python 规则和风险矩阵，输出 BLOCK / INSUFFICIENT_DATA / MANUAL_REVIEW / PASS |
| 人工审核 | 有 State 模型，没有审核节点、挂起和恢复接口 |
| 交付 | `dispatch://` 是逻辑标识；入口可写 Markdown + JSON，不会实际派单或控制设备 |

## 运行

从项目根目录运行。依赖列表是 `requirements.txt`；当前环境验证通过，尚未验证全新环境安装。
`pyproject.toml` / `uv.lock` 的依赖覆盖仍不完整，不能据此宣称所有模块均已安装。

业务数据默认存放在 `data/scada.db`，自动建表，无需数据库服务。
`.env.example` 提供配置模板；密钥只放在被 Git 忽略的 `.env` 或环境变量中。

```powershell
# 无模型调用，默认写入 SQLite 后查询
python scripts/run_demo.py

# 不经业务数据库，直接读取自制 CSV
python scripts/run_demo.py --source csv

# SQLite + 实际 DeepSeek 时序描述，生成报告
python scripts/run_demo.py --online --output docs/sqlite_deepseek_report.md
```

脚本生成 361 条合成采样和演示 JSON 规程，不预填分析结果。SQLite 导入仅替换演示设备
`PUMP-DEMO-BEARING-01` 在案例窗口内的数据。演示材料不代替正式手册。
每次运行使用新 trace_id；最高温度 85.5℃、最高振动 5.25 mm/s，预期 BLOCK / CRITICAL。

[已验证的 SQLite + DeepSeek 报告](docs/sqlite_deepseek_report.md) 和
[完整状态 JSON](docs/sqlite_deepseek_report.json) 保留为本次验证记录。该记录未使用向量 RAG。

`main.py` 仅导出流程图，包命令 `centripump-phm` 目前仍打印 Hello，实际运行入口见上述脚本
和 `src/orchestrator/runner.py:run_diagnosis`。

## 架构和交接文档

- [流程、State 和模块接口](docs/architecture.md)：逐节点读写、错误路径、配置和存储边界。
- [RAG 核实及接入待办](docs/rag_integration.md)：已有能力、当前阻塞、输出映射和验收条件。
- [安全门禁](docs/safety_guard.md)：真实决策优先级与尚未实现的审核闭环。
- [日志](docs/logging.md)：实际记录范围和限制。
- [Data Agent](src/sub_agents/data_agent/data_agent_README.md)、[Vision Agent](src/sub_agents/vision_agent/vision_agent_README.md)。
- [流程图](docs/diagnosis_graph.png)：与当前固定拓扑一致，已核对并保留。

## 验证

本机共有 28 项测试通过。覆盖 State 契约、日志上下文、安全门禁、CSV 到报告及 SQLite
落库/查询/事务。组员此前文档中的其他测试文件不在当前仓库中，不据此报告额外测试数量。

```powershell
# 将本次测试 checkpoint 与日常任务库隔离
$env:PHM_CHECKPOINT_DB = Join-Path $env:TEMP ('phm-tests-' + [guid]::NewGuid().ToString() + '.db')
python -m pytest -q
Remove-Item Env:PHM_CHECKPOINT_DB
```

测试不需要真实 API 调用。默认业务库和演示 checkpoint 已忽略；历史已跟踪的
`data/checkpoints.db` 仍会显示运行改动，本次不将其提交。

## 本次文档清理

删除含虚拟环境内容的旧 `tree.txt` 和旧 CSV 演示报告及 JSON，移除重复的临时 SQLite
离线报告。重写过时模块说明、安全设计稿和日志示例，保留一份最新在线案例报告。
本次先核实接口和记录现状，没有把 RAG 或人工审核描述成已经接通。
