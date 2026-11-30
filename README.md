# CentriPump-PHM

当前版本：`v0.30.0`（Schema `5.0`）。面向工业离心泵的生产级监测管理与多轮连续排障智能诊断系统：后端提供协议化设备通道与工单契约、真实设备外部接口（外部时序数据库自动拉取与外部 HTTP/网关接入）、PC 控制台与配套安卓手机端（`助理` 对话、可点击展开高亮的 `source_id` 推理依据胶囊、图片/文本流式呈现与中间过程展示、故障自动回退与跨退出草稿持久化、历史记录抽屉、多码精准识别与点选配对 + 实时同步 PC 端 `工单` 与 `设备` 1s SSE 通道，支持双指捏合缩放与长按右键菜单），并以 LangGraph 编排确定性语义切分与确定性时序现象模板、多模态视觉、带多轮历史消解与跨界快速短链的 CUDA 加速纯检索 RAG、检索后条件分流与新现象动态重归因、单次批量列表提交工具（全资料预标 `source_id`）、确定性硬性安全提醒、确定性格式护栏与上游 API 故障熔断；生产数据域与无头平行外部现场模拟器（[docs/simulator.md](docs/simulator.md)）彻底双域隔离，同时提供原生安卓壳客户端（`android/`）与本机受控 PC 桌面控制台（`/console`）。

每次代码、前端或配置迭代均须：1）同步递增项目版本号与安卓 `versionCode`/`versionName`，并在 [docs/changelog.md](docs/changelog.md) 逐字记录用户要求原文与完整实现；2）重新编译调试版安卓 APK（`android\gradlew.bat -p android assembleDebug`）以刷新 `app-debug.apk`、`output-metadata.json` 与 PC 控制台下载二维码（`?v=...&b=...&t=...` 防缓存版本戳）。

## 主图链路

```text
START → start_node → engineer_text / data / vision（三路并行）
      → evidence_merge → manual（改写 + CUDA 召回重排 + 按需补查，直传 Top-4 原文）
      ├─ [有可用时序或视觉缺陷] → reasoner → safety_notice
      └─ [纯规程问答/边界短链] ───────────→ safety_notice
      → assistant_reply → rule_reviewer → archiver → END
```

- `start_node`：位号校验、时间窗 UTC 规范化与单端 30 分钟补齐；双端皆空时保留为空以支持纯文字问答。
- `engineer_text`：调用大模型提取现场现象与诉求并逐字核验原文摘录，防止凭空改写。
- `data`：私有子图 `fetch → analyze → summarize`，提取分段统计与驱动端/非驱动端轴承阈值规则（无时间窗时直接跳过不报错）。
- `vision`：有现场图时逐张隔离执行 OCR 可信度评估与多模态视觉缺陷识别；多轮补传图片时增量合并前序观测。
- `evidence_merge`：汇总当前回合可用模态来源、真实证据指针白名单与降级步骤。
- `manual`：私有子图执行查询拆解、BGE 稠密召回、CrossEncoder 重排、审阅补查与规程提炼，跨轮累计并去重手册证据。
- `reasoner`：基于白名单证据生成多假设归因参考提议并强制校验引用归属；缺失客观实测时标注待核验而非阻塞下游解答。
- `safety_notice`：非模型化确定性硬性安全提醒引擎（`rules/safety_notice.py`），识别高危实测红线与文本险情并置 `DANGER`/`popup_required` 状态，从不删改助理答复。
- `assistant_reply`：强制调用 `EmitLogicNodeTool` 与 `FinalizeDiagnosisTurnTool` 工具输出因果逻辑链，程序化完成与实测/前文/视觉/手册的隐藏绑定并剥离正文内部锚点，同步维护可勾选 `repair_steps`。
- `rule_reviewer`：调用独立复审模型对照国标阈值、硬性底线与 `logic_chain_audit`（声明+绑定依据真值对照表）审查当轮逻辑链，标出冲突节点 `flagged_node_ids` 并按需升级红色弹窗。
- `archiver`：汇总证据溯源链与结构化存档校验哈希 `archive_sha256`（仅落盘 JSON 会话存档，不生成文本报告）。

## 快速启动

环境要求 Python `>=3.11`。复制 `.env.example` 为 `.env` 并填入 `DEEPSEEK_API_KEY`；局域网密钥 `PHM_LAN_KEY` 留空时首次启动自动生成并持久化至 `data/.lan_key`。

```powershell
# 1. 启动局域网智能诊断服务（固定 8765 端口 + UDP 8766 自动发现；加 --window 弹出手机窗，加 --console 弹出 PC 控制台）
.venv/Scripts/python.exe scripts/lan_server.py

# 1b. 一键启动 PC 桌面控制台（自动探测并按需拉起后端）
.venv/Scripts/python.exe scripts/pc_console.py

# 2. 构建向量知识库（70,672 汉字维修指南 + 演示规程，共 493 个检索块）
.venv/Scripts/python.exe -m scripts.build_knowledge_base --source data/manuals --reset

# 3. 生成 24 小时全天 SCADA 数据集（17,280 点）并同步写入 SQLite 与 CSV
.venv/Scripts/python.exe -m scripts.scada_generator --device PUMP-IS100-80-160-01 --start 2026-09-15T00:00:00 --scenario full_day --seed 20260915 --clean --csv-out data/sample_inputs/full_day_2026-09-15_scada.csv

# 4. 批量运行 6 个典型故障测试案例生成 JSON 存档（可加 --multimodal 挂载案例 05 现场渗漏图）
.venv/Scripts/python.exe scripts/run_typical_cases.py --multimodal

# 5. 单跑指定案例与全量自动化测试
.venv/Scripts/python.exe main.py --state data/sample_inputs/cases/case_03_bearing_dry_trip.json --archive-out data/frontend_jobs/cli_case03_archive.json
.venv/Scripts/python.exe -m pytest -q
```

## 文档导航

- [版本管理与更新日志](docs/changelog.md)：历次版本号、用户要求原文与 AI 完整实现记录。
- [系统架构与公共 State](docs/architecture.md)：十一个节点写权限白名单、十个顶层区域与逻辑链防伪闭环。
- [子图隔离与断点恢复](docs/state_flow.md)：私有请求契约、三级存储作用域、多轮存档续接与中断恢复入口。
- [向量 RAG 接入说明](docs/rag_integration.md)：文档分块、双阶段召回重排、审阅补查与规程提炼。
- [硬性安全提醒与连续排障循环](docs/safety_and_loop.md)：红色高危弹窗触发条件、独立 AI 规则与逻辑链复审及多轮问答。
- [局域网前端与自动连接规范](docs/frontend.md)：单一局域网通道、密钥鉴权、可点击逻辑链跳转界面与四视图收纳。
- [全天数据集与典型案例](docs/cases/README.md) · [工业离心泵原理与维修指南](data/manuals/industrial_centrifugal_pump_guide.md)
- [日志与执行观测](docs/logging.md) · [时序子图说明](src/sub_agents/data_agent/data_agent_README.md) · [视觉节点说明](src/sub_agents/vision_agent/vision_agent_README.md)
