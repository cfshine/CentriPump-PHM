# CentriPump-PHM

基于 LangGraph 的离心泵诊断原型。主图九个节点已有实现，组员向量 RAG 已接入 manual 节点。
保持原目录结构，业务数据使用 SQLite；模型凭据只放本地 .env。

## State 与恢复配置

当前契约为 schema 2.2。Data / RAG 使用独立 Input / 私有 State / Output，子图继承主图
checkpointer=None，入口同步持久化；原始数据、检索材料、逐图观测和模型调用指标单独归档。
恢复方法和业务表说明见 [State 流转与持久化约定](docs/state_flow.md)。
最新 [状态整改后的在线报告](docs/state_flow_report.md) 和 [调用记录](docs/state_flow_audit.json)
包含真实多模态全流程结果；此前报告作为阶段验证记录保留。

## 已实现的流程

```text
start_node → engineer_text / data / vision（三路并行）
           → evidence_merge → manual → reasoner → safety_guard → reporter
```

- start：身份与时间校验、UTC 规范化，补齐缺失窗口。
- engineer_text：在线结构化提炼；现象摘录必须能在原文逐字定位。
- data：私有子图 fetch → analyze → summarize；采样先归档再统计，在线描述失败仍保留统计。
- vision：图片读取、OCR、视觉模型及逐图失败隔离；离线模式有图时明确记录未执行。
- evidence_merge：汇总真实证据引用、可用来源、摘要、失败与降级。
- manual：私有阶段子图，复用组员 Dense / CrossEncoder、重写、审阅和补查，再适配出处并提炼规程。
- reasoner：在线生成受控故障候选并校验证据引用；离线保留确定性规则路径。
- safety_guard：确定性裁决和动作保护，检查检索失败、归因失败与流程降级。
- reporter：交付摘要、受保护动作、完整溯源与哈希；入口导出 Markdown / JSON。

## 环境与运行

使用 Python >=3.11。依赖已补充到 pyproject.toml、requirements.txt、uv.lock。
可执行 uv sync --extra test 安装；本次在现有 .venv 中复用已安装的科学计算库并补装 RAG 依赖，
尚未对锁文件的全新环境做完整安装验收。SciPy 已按 Python 版本设置兼容约束。

复制 .env.example 的配置到本地 .env 并填写 DeepSeek 密钥。RAG 默认示例模型是
BAAI/bge-small-zh-v1.5 和 cross-encoder/mmarco-mMiniLMv2-L12-H384-v1，支持改为本地目录。
本机模型缓存放在现有 .venv/cache 内；Chroma 使用组员原有目录，均不提交模型/索引。

```powershell
# 初次建库，使用自制演示资料，默认增量写入，不清空集合
.venv/Scripts/python.exe -m scripts.build_knowledge_base --source data/manuals/demo_rag_manual.md

# 完全本地：SQLite + 真实向量召回/重排 + 原文规程摘录 + 规则归因
.venv/Scripts/python.exe scripts/run_demo.py --rag --output docs/rag_local_report.md

# 在线：增加 DeepSeek 文本提炼、数据描述、查询重写、规程提炼和综合归因
.venv/Scripts/python.exe scripts/run_demo.py --online --rag --output docs/rag_diagnosis_report.md

# 全节点多模态案例：附加仓库演示热像图
.venv/Scripts/python.exe scripts/run_demo.py --online --rag --image data/sample_inputs/vision/thermal_bearing.png --output docs/rag_multimodal_report.md

# 显式关键词演示通道（不代表向量 RAG）
.venv/Scripts/python.exe scripts/run_demo.py

# 自定义任务：提供符合 DiagnosisState 的 JSON
.venv/Scripts/python.exe main.py --state data/sample_inputs/my_task.json --report docs/my_report.md
```

analysis_mode 控制是否调用在线模型；manual_backend 默认 rag，演示脚本只有 --rag 才选择该通道，
否则显式选择 keyword。业务库默认 data/scada.db，PHM_CHECKPOINT_DB 可覆盖主图 checkpoint。

## 验证结果与边界

- [本地真实 RAG 主图报告](docs/rag_local_report.md)：361 条采样，实际 Dense + 重排、原文摘录，BLOCK / CRITICAL。
- [全在线 RAG 报告](docs/rag_diagnosis_report.md)：DeepSeek 文本/数据/规程/归因与真实向量召回、重排均成功。
- [多模态全节点报告](docs/rag_multimodal_report.md)：增加真实热像图分析；OCR 未生效会在限制项记录。
- [此前 SQLite + DeepSeek 报告](docs/sqlite_deepseek_report.md)：历史记录，当时仅数据描述使用在线模型，未接向量 RAG。
- 当前 53 项测试通过，包括受控在线全图、失败路径、证据引用和重排分数；LANGGRAPH_STRICT_MSGPACK=true 下同样通过。
- uv lock --check --offline 已通过；命令为 .venv/Scripts/python.exe -m pytest -q。

不加 --image 的案例记录 NO_IMAGE；附演示热像图的案例已真实验证视觉调用及缺陷写入。
工单不连接外部派发系统，人工审核也尚无独立节点。当前已实现的是固定主图节点和本地报告交付。

## 文档

- [流程与 State](docs/architecture.md)
- [RAG 接入和复现](docs/rag_integration.md)
- [安全门禁](docs/safety_guard.md)、[日志](docs/logging.md)
- [Data](src/sub_agents/data_agent/data_agent_README.md)、[Vision](src/sub_agents/vision_agent/vision_agent_README.md)
