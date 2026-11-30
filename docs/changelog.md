# 版本管理与更新日志

本仓库实行强制版本递增、同步重编安卓安装包与双轨更新日志规范：每次涉及代码、配置、前端或文档架构的改动，必须同步递增 [pyproject.toml](../pyproject.toml)、[__init__.py](../src/centripump_phm/__init__.py) 与 [build.gradle.kts](../android/app/build.gradle.kts)（`versionCode` / `versionName`）的版本号，**重新编译更新调试版安卓 APK 与带版本戳的下载二维码**，并在本文档**逐字原文记录用户要求**、**完整记录 AI 的具体实现**。

## v0.30.0（2026-11-30）

- **用户要求原文**：
  > 等等，在控制台增加一个各厂商baseurl和密钥的填入功能吧，省的用的时候到项目文件里一个个的找。

- **AI 具体实现**：
  - **新增多厂商大模型配置仓库与运行时全链路热重载（[llm_config.py](../src/utils/llm_config.py)、[llm_client.py](../src/utils/llm_client.py)、[vision_client.py](../src/sub_agents/vision_agent/vision_client.py)、[manual_llm.py](../src/sub_agents/manual_agent/manual_llm.py)、[.gitignore](../.gitignore)）**：
    - 内置 10 个主流/兼容厂商预设（`DeepSeek`、`OpenAI`、`通义千问`、`智谱 GLM`、`Moonshot`、`火山方舟`、`硅基流动`、`Gemini`、`OpenRouter`、`自定义兼容`），每个厂商独立持久化保存 `base_url`、`api_key`、`model`、`vision_model` 至本机忽略文件 `data/.llm_providers.json`，未保存时自动回退 `.env` 环境变量与默认地址；
    - 升级 `llm_client.reload_llm_clients()` 按厂商模式自动适配 DeepSeek 原生参数（`thinking=disabled`）与标准 OpenAI 兼容 `ChatOpenAI`，并同步刷新主图推理/对话模型、多模态视觉模型（`get_vision_model()`）与手册 RAG 子图模型缓存（`manual_llm.reset_llm_cache()`），无需重启后端即时生效；
    - 提供最小 1-token 对话探测 `test_provider_connection()`，直接返回耗时毫秒数或 401/402/403/404/429/5xx 诊断提示。
  - **新增仅本机回环访问的控制台模型接口 API（[api.py](../src/frontend/api.py)）**：
    - 新增 `GET /api/console/settings/llm`、`POST /api/console/settings/llm` 与 `POST /api/console/settings/llm/test`（受 `_require_local_console` 保护，局域网访问直接 403），GET 响应与运维审计日志严禁出现任何明文密钥；留空密钥保存默认保留既有密钥，支持独立清除已存密钥；同步更新 `_build_health_snapshot()` 与 `assistant` 后台状态展示当前激活厂商与模型。
  - **PC 控制台「设置 → 智能助理」新增「模型接口」配置面板与验证（[console/index.html](../src/frontend/console/index.html)、[console/console.css](../src/frontend/console/console.css)、[console/console.js](../src/frontend/console/console.js)、[test_pc_console.py](../tests/test_pc_console.py)）**：
    - 在「智能助理」子页签增设平级「模型接口」卡片：横向等高厂商胶囊（含已配绿点与 `生效` 徽标）、`Base URL` / `API Key`（支持显隐切换且保存/切换后自动恢复隐藏）/ `推理模型` / `视觉模型`（带常用模型 `datalist` 推荐）与 `保存并启用` / `仅保存` / `测试连接` / `默认地址` / `清除密钥` 操作栏，遵循交互后校验（`:user-invalid` + 动态 `aria-invalid`/`aria-describedby`）与防轮询覆盖编辑草稿；
    - 补充 `test_console_llm_providers_crud_isolation_and_hot_reload` 回归测试并完成浏览器明/暗双色视觉复查；同步递增项目版本至 `v0.30.0`（`versionCode = 31`）并重编调试版安卓 APK。

## v0.28.0（2026-11-28）

- **用户要求原文**：
  > 1.你的说法问题不大，照你说的做吧。

- **AI 具体实现**：
  - **修复「证据融合 → 规程检索」自然语言查询构造与多轮指代消解（[nodes.py](../src/orchestrator/nodes.py)、[manual_agent/\_\_init\_\_.py](../src/sub_agents/manual_agent/__init__.py)）**：
    - `evidence_merge_node` 生成 `evidence_summary` 时剔除 `EMPTY` 空数组与 `"无图片：未提供现场图片..."` 占位噪音；
    - 新增 `build_manual_query_and_history()`，将首轮与追问统一拼装为纯净自然语言（用户原话 + 实际命中的阈值规则/时序摘要/视觉缺陷或画面描述，杜绝生 JSON 直接进入改写或稠密向量计算），并在多轮追问时自动提取最近 2 轮问答摘要注入 `run(..., history=history)` 消解“它/该部件”指代。
  - **「规程检索」内部跨界短链跳过无效审阅补查（[manual_review.py](../src/sub_agents/manual_agent/manual_review.py)）**：
    - 新增 `CLEAR_OFFTOPIC_COSINE = 0.42` 与 `_best_report_cosine()`：当首轮所有子问题在向量库中的最高余弦相似度低于 `0.42`（明显闲聊或无关内容）时，`assess_retrieval()` 直接返回空列表跳过 `review_node` 大模型审阅与 `supplement_node` 二次检索；近邻擦边提问 `[0.42, 0.50)` 仍保留审阅补查能力。
  - **多轮连续排障现场新现象动态重归因（[runner.py](../src/orchestrator/runner.py)）**：
    - 在 `run_followup()` 中增加 `_FOLLOWUP_OBSERVATION_CUES` 现场新观测检测：纯询问操作规程步骤时继续复用首轮归因结果以节省耗时；当工程师口头补充新的现场检查现象或读数变化（如盘车卡死、拆检磨损、油位/泄漏/异响变化等）时，自动重置 `reasoning` 触发 `reasoner` 结合新证据重评候选假设。
  - **打通手机端与 PC 控制台 `node.bindings` 可点击溯源预览闭环（[web/app.js](../src/frontend/web/app.js)、[web/styles.css](../src/frontend/web/styles.css)、[console/console.js](../src/frontend/console/console.js)）**：
    - 手机端替换旧版无效字段引用，新增 `buildLogicChainFold()`、`resolveBindingGroundTruth()` 与纯 DOM 安全高亮 `buildHighlightedTextFragment()`：在「推理与依据」折叠区渲染 `现象 / 机理 / 措施` 阶段徽标与可点击 `.logic-binding-chip` 依据胶囊，点击即可就地展开对应手册原文（高亮 `quote_span` 关键摘录）、实测指标、分段规则或一键查看现场原图；PC 控制台存档详情弹窗同步展示完整推理节点与绑定依据；全工程版本同步递增重编 APK 至 `v0.28.0`（`versionCode = 29`）。

## v0.27.0（2026-11-27）

- **用户要求原文**：
  > 1.把 data/summarize 改成纯确定性模板。2.给各种资料标好id再喂给模型，工具允许一次性注入整个列表参数，得到情况分析列表。3.复查护栏只检查一下格式是否完整就行了。4.语义解析调用大模型是没必要的。5.系统内部的故障，包括api错误是需要反馈和终止终端的等待，终端的回退到回车之前的状态。用户就算退出终端，只要没有手动清除输入的图片和文本，对话框都会延续状态，方便故障恢复，或者用户再次使用时快速输入。
  >
  > 就这些。

- **AI 具体实现**：
  - **取消 `data/summarize`、`engineer_text` 与 `rule_reviewer` 三处冗余大模型调用（[data_nodes.py](../src/sub_agents/data_agent/data_nodes.py)、[nodes.py](../src/orchestrator/nodes.py)）**：
    - `data/summarize` 改为纯确定性规则/统计模板汇总（零大模型与零数字幻觉），保留 `OK`/`PARTIAL`/`EMPTY` 行为与 1~6 条带白名单 `evidence` 的 `DataDescription` 契约；
    - `engineer_text_node` 改为纯确定性子句与诉求切分（自动剥离 `[附件 ...]` 尾注，保证 `observations` 为原文逐字子串）；
    - `rule_reviewer_node` 改为纯确定性格式完整性护栏（`deterministic-format-guard`，在控制台与时间线显示 `格式护栏 / 格式通过 / 格式异常`），校验正文非空、逻辑链拓扑、绑定引用与内部标识零泄漏。
  - **全资料统一标 `source_id` 与单次批量列表提交工具（[logic_chain.py](../src/orchestrator/logic_chain.py)、[execution_store.py](../src/utils/execution_store.py)、[nodes.py](../src/orchestrator/nodes.py)、[assistant_turn.yaml](../configs/prompts/assistant_turn.yaml)）**：
    - `reasoner_node` 与 `assistant_reply_node` 为 `engineer_input_source_id`、`data.measurements`、`data.threshold_flags`、`vision.images`/`findings`、`manual.evidences`、`existing_steps` 与 `upstream_catalog` 全部标注精确 `source_id`；
    - 新增 `SubmitAnalysisListTool` 批量列表工具并更新 `invoke_tool_loop_recorded`，支持单轮 1 次工具调用直接提交 `lead_in` 与完整 `nodes` 列表（同时保留 `EmitLogicNodeTool` 兼容旧测试与兜底构造）。
  - **系统/API 致命故障快速熔断、终端等待终止、状态回退与跨退出草稿持久化（[llm_errors.py](../src/utils/llm_errors.py)、[api.py](../src/frontend/api.py)、[web/app.js](../src/frontend/web/app.js)、[web/index.html](../src/frontend/web/index.html)、[web/styles.css](../src/frontend/web/styles.css)）**：
    - 新增 `FatalSystemError` 与 `classify_fatal_error()`，精准识别 `402` 余额不足、`401` 鉴权失败、`403` 权限不足、`429` 限流、`5xx` 与超时/断网，在模型执行层与各子图异常边界立即熔断上抛，不再静默降级连续撞墙；
    - 后端 `_fail_live_job()` 对新会话失败自动清理临时图片、解除幂等占坑并在存档列表隐藏空壳，对已有会话追问失败自动回退保留前一轮完整状态，SSE 立即下发带中文提示与 `error_code` 的 `event: error`；
    - 手机端收到任意请求/SSE/轮询故障立即终止加载与轮询、取消发送锁、恢复回车前的历史消息区与输入文本/图片/附件/设备/时间窗，并在顶部提示可关闭错误条；同时接入 `localStorage` + `IndexedDB`（`centripump_phm_drafts`）双层草稿持久化，退出终端重进只要未手动清除即可自动延续输入框文字、选定设备、时间窗、图片缩略图与附件；全工程版本同步递增重编 APK 至 `v0.27.0`（`versionCode = 28`）。

## v0.26.0（2026-11-27）

- **用户要求原文**：
  > 1.删掉 规程检索 尾部那次独立的大模型总结步骤，让它只保留「改写 + 召回重排 + 按需补查」，把精选出的 4 条手册原文直接往下传。
  > （这个可以，就这么改）
  > 2.分链也可以，但是至少也应该在检索专家后面经过一次rag，避免它一次检索都不做，而且闲聊本身就应该是被禁止的，而且也没办法提前知道是否是在闲聊。
  >
  > 改吧。

- **AI 具体实现**：
  - **去掉「规程检索」尾部独立大模型总结并直传 Top-4 原文（[manual_agent/\_\_init\_\_.py](../src/sub_agents/manual_agent/__init__.py)、[manual_agent.py](../src/sub_agents/manual_agent/manual_agent.py)、[nodes.py](../src/orchestrator/nodes.py)）**：
    - `adapt_manual_result()` 新增 `MAX_MANUAL_EVIDENCES = 4` 上限，默认只执行确定性片段映射（`generation_status="SKIPPED"`，零大模型总结调用，仅保留显式 `synthesize` 注入兼容性）；`manual_node` 改调 `run_manual_pipeline(state)`，并在 `reasoner_node` 与 `assistant_reply_node` 中直接透传 Top-4 精选原文片段（`id / section / locator / quote[:420]`），消除重复二次总结耗时。
  - **新增 RAG 后置条件分流短链与严格禁闲聊领域边界（[graph.py](../src/orchestrator/graph.py)、[reasoner.yaml](../configs/prompts/reasoner.yaml)、[assistant_turn.yaml](../configs/prompts/assistant_turn.yaml)、[api.py](../src/frontend/api.py)、[web/app.js](../src/frontend/web/app.js)）**：
    - 所有请求仍强制先完成 `manual` RAG 检索后再进入 `route_after_manual()` 条件分流：仅当具备可用实测时序（`OK`/`PARTIAL`）或视觉检出缺陷（`DEFECT_FOUND`）时才进入 `reasoner`（在同一次调用内直读 Top-4 手册原文完成机理对照与多假设归因）；无实测且无视觉缺陷时跳过 `reasoner`（进程时间线标记为 `短链跳过`，会话摘要标记为 `QA_DIRECT / 规程直答`），直接汇入 `safety_notice → assistant_reply → rule_reviewer → archiver`。
    - 在 [assistant_turn.yaml](../configs/prompts/assistant_turn.yaml) 新增第 7 条规则，严禁任何闲聊或跨领域延展；遇非离心泵提问或无关图片时克制拒答并引导补充设备位号、工况或清晰的设备/表计照片，全工程版本同步递增重编 APK 至 `v0.26.0`（`versionCode = 27`）。
  - **实测耗时与回归验证**：
    - 预热服务端（`127.0.0.1:8765`，CUDA embedding + reranker 就绪）下实测短链各分支：**无关图片礼貌拒答 `9.42s`**（`v0.24.0` 为 `88.1s`，`v0.25.0` 为 `16.64s`）、**纯闲聊拒答 `6.45s`**、**纯手册机械密封/EPDM 问答 `8.80s`**、**无时序单设备提问 `8.79s`**；全部先经 `manual` RAG 且在后置分流跳过 `reasoner`。
    - 全量重载故障链路实测（`PUMP-IS100-80-160-01` 601 帧历史时序，`BEARING_DEGRADATION / DANGER / ALIGNED`）：取消 `ManualSynthesis` 后 `manual/adapt` 耗时仅 `0.9ms`（`generation_status="SKIPPED"`），`reasoner`（`3.71s`）+ `assistant_turn`（`5.79s`）+ `rule_reviewer`（`0.94s`）合计 `10.44s`；冷启动脚本含 `39.16s` 嵌入/重排模型加载总计 `75.65s`。

## v0.25.0（2026-11-26）

- **用户要求原文**：
  > 1.这耗时也太久了，哪里出问题了，必须优化，必须压缩到二十秒以内。2.手机端也可以双指拉伸和收缩的，还可以长按表示右键。3.如果将演化轴拉出数据范围，再同步，所有的数据演化都会卡住，演化轴不能拖出数据范围。

- **AI 具体实现**：
  - **端到端诊断延迟从 `88.1s` 压降至 20 秒以内（[knowledge_base.py](../src/sub_agents/manual_agent/knowledge_base.py)、[retriever.py](../src/sub_agents/manual_agent/retriever.py)、[manual_llm.py](../src/sub_agents/manual_agent/manual_llm.py)、[image_io.py](../src/sub_agents/vision_agent/image_io.py)、[nodes.py](../src/orchestrator/nodes.py)、[logic_chain.py](../src/orchestrator/logic_chain.py)、[api.py](../src/frontend/api.py)、`configs/prompts/*.yaml`）**：
    - 定位三大真实瓶颈（以 `field-120242-5bfb54` `88.1s` 库表流水为例）：1）`api.py` 启动未预热 `llm_client` / `diagnosis_graph`，首问承担 ~15.3s 冷导入等待；2）`EMBEDDING_DEVICE` / `RERANKER_DEVICE` 默认回落 CPU 且首次进入 `manual` 才加载 `bge-small-zh-v1.5` 与 `mmarco-mMiniLMv2-L12-H384-v1`（仅 `manual:retrieve` 达 23.69s，`manual:supplement` CPU float32 重排 5.18s）；3）视觉（1280px/2048px）、规程合成（2,852 输出 token / 13.82s）、归因（1,904 输出 token / 8.20s）、逻辑链生成（2,038 输出 token / 9.38s）输出冗长导致连续 4 次大模型高输出等待。
    - 实施全链路优化：新增 `_resolve_device()` 在可用时自动启用本机 CUDA（GTX 1660 Ti）+ FP16 重排（含 CPU 异常兜底），在 `create_app(..., warmup_runtime=...)` 服务启动守护线程中异步完成 `llm_client`、`diagnosis_graph`、`get_rewriter()`、`get_reviewer()` 与 `warm_up_retriever()` 全量预热（单测环境自动跳过）；收敛多查询检索规模（`DEFAULT_MAX_SUB_QUESTIONS=2`、`DEFAULT_RECALL_K_PER_QUERY=8`、`DEFAULT_TOP_K_PER_QUERY=2`、`MAX_NEXT_QUERIES=2`）与规程/归因/逻辑链输入摘录；将视觉编码上限收紧至 `1024px / 2MB`，并收紧五大 YAML 提示词的输出字数与条目预算，完整保留十一个节点契约与安全/引用防伪底线。同图同问实测端到端耗时由 `88.1s` 降至 **`16.64s`**（语义解析 `15.3s→1.05s`、视觉 `18.5s→2.08s`、规程检索 `49.4s→7.34s`、归因 `8.2s→1.92s`、答复 `9.4s→3.83s`、复审 `2.6s→1.22s`），设备振动排查提问实测 **`14.76s`**。
  - **手机端双指捏合缩放与长按弹出右键菜单（[web/index.html](../src/frontend/web/index.html)、[web/styles.css](../src/frontend/web/styles.css)、[web/app.js](../src/frontend/web/app.js)）**：
    - 在 `attachMobileChartInteractions()` 中增加双指触控捏合缩放（双指张开放大、捏合缩小），缩放中心稳定锚定演化轴且阻断 WebView 原生页面缩放；增加约 `450ms` 单指长按（与桌面端 `contextmenu`）弹出不透明高对比操作菜单 `#mobile-chart-context-menu`（`同步全部通道` / `查看指标` / `演化轴归位` / `恢复实时`），并接入外部点击与安卓系统返回键 `__phmHandleBack` 自动关闭。
  - **演化轴严格限定数据范围与同步不断流修复（[console/console.js](../src/frontend/console/console.js)、[web/app.js](../src/frontend/web/app.js)、[build.gradle.kts](../android/app/build.gradle.kts)）**：
    - 双端所有通道状态新增 `earliestMs`（源自 `device_bounds.min_time`）与 `liveLagMs` 追踪，实现 `clampAxisToDataBounds()` / `clampMobileAxisToDataBounds()`：拖拽演化轴、平移视窗、滚轮/双指缩放、SSE 新帧推进及右键/长按「同步全部通道」均将 `axisMs` 严格钳制在 `[earliestMs, latestMs]` 与当前可见交集内，无法再被拖出真实数据范围。
    - 修复「同步全部通道」因复制窗口外坐标及 `followLive = false` 并用空序列覆盖 `st.points = []` 导致的全局演化卡死：当同步窗口触达实时右边界时自动恢复 `followLive = true` 并延续 `liveLagMs`，历史回看检索一律采用非破坏性点位合并且绝不清空已有实时曲线；同步升版全工程并重编安卓 APK 至 `v0.25.0`（`versionCode = 26`）。

## v0.24.0（2026-11-26）

- **用户要求原文**：
  > 终端设备太多了，清理一下

- **AI 具体实现**：
  - **新增终端会话单条删除与一键批量清理接口（[lan.py](../src/frontend/lan.py)、[api.py](../src/frontend/api.py)）**：
    - 在 `MobileSessionTracker` 中新增 `delete_session()` 与 `prune_sessions(remove_revoked=True, remove_loopback=...)`，同步维护内存缓存与 `data/frontend_jobs/ops.db` 中的 `mobile_sessions`、`revoked_device_keys` 表。
    - 控制台后端新增 `DELETE /api/console/mobile/sessions/{session_id}` 与 `POST /api/console/mobile/sessions/prune?include_loopback=...`，清理历史失效及本机调试会话的同时写入操作审计日志。
  - **控制台「已接入终端」卡片升级与现网历史库清理（[console/index.html](../src/frontend/console/index.html)、[console/console.js](../src/frontend/console/console.js)、[build.gradle.kts](../android/app/build.gradle.kts)）**：
    - 「已接入终端」列表改为展示可读终端名 + 会话 ID（如 `Android 原生壳 · mob-...`）及中文状态（`在线` / `已下线`），每行提供「删除」按钮并在存在失效或环回测试终端时显示卡片右上角「清理」按钮；同步清空现网 `ops.db` 内残留的 `127.0.0.1` 与 `REVOKED` 历史记录（完整保留局域网真机会话），全工程同步升版重编 APK 至 `v0.24.0`（`versionCode = 25`）。

## v0.23.0（2026-11-26）

- **用户要求原文**：
  > 1.图片上传无效，也没显示上传图片。2.加载动效和流式传输没做，让人以为系统卡住了。3.中间过程也应该有所呈现，让人知道系统进行到哪一步了。4.扫描程序会直接锁定第一个遇到的二维码，如果附近有很多二维码就得小心翼翼的对准再扫。
  >
  > 而且下面那个加载设备按钮太丑了，为什么会需要这么长一条。

- **AI 具体实现**：
  - **修复图片上传未进助理答复及前端不显示缩略图（[logic_chain.py](../src/orchestrator/logic_chain.py)、[nodes.py](../src/orchestrator/nodes.py)、[assistant_turn.yaml](../configs/prompts/assistant_turn.yaml)、[api.py](../src/frontend/api.py)、[app.js](../src/frontend/web/app.js)）**：
    - 修复根因：`build_upstream_catalog()` 此前仅收录 `vision.findings`，当图片被判为 `NO_DEFECT`（例如无缺陷或非设备图）时 `upstream_catalog` 中不存在任何 `vision:*` 条目且 `assistant_reply_node` 未透传 `state.vision`，导致答复模型误以为“未上传任何图片”；现补充 `vision:{image_id}` 识别摘要条目、`assistant_reply_node` 显式透传 `vision` 状态与单轮增量 `added_image_ids`，并更新系统提示词强制回应视觉内容。
    - 后端新增鉴权安全画像路由 `GET /api/archives/{trace_id}/images/{image_id}`（限定 `uploads_dir` 目录防越权）；手机端提交瞬间即在用户气泡渲染本地缩略图，回看历史对话时从新接口拉取并支持点击弹出 `#image-preview-dialog` 大图查看。
  - **新增实时中间过程呈现、加载动效与 SSE 流式答复（[logger.py](../src/core/logger.py)、[runner.py](../src/orchestrator/runner.py)、[api.py](../src/frontend/api.py)、[styles.css](../src/frontend/web/styles.css)、[app.js](../src/frontend/web/app.js)）**：
    - 在 `logger.stream_graph` 与 `runner.run_diagnosis/run_followup(..., on_node_update=...)` 中接入 LangGraph 节点级实时回调；后端 `/api/diagnose` 与 `/api/archives/{trace_id}/turns` 维护每轮阶段时间轴（`语义解析 → 时序分析 → 视觉识别 → 证据融合 → 规程检索 → 综合归因 → 安全核验 → 生成答复 → 规则复审 → 归档保存`），并通过新增 SSE 接口 `GET /api/archives/{trace_id}/stream` 实时推送 `stage`、`delta` 与 `done` 事件。
    - 手机端引入符合可访问性与降动态偏好的 `<progress class="loading-spinner">` 旋转环、秒表计时器、实时展开/完成后可折叠的《过程》时间线卡片以及流式正文光标动效。
  - **多二维码精准框选、抗误锁与交互式点选（[index.html](../src/frontend/web/index.html)、[styles.css](../src/frontend/web/styles.css)、[app.js](../src/frontend/web/app.js)）**：
    - 新增 `classifyQrPayload()` 严格区分 `配对码`、`安装包码（/api/lan/apk）` 与 `非配对码`，禁止再对邻近非配对码误锁；收窄取景框（`inset: 22%` 暗角遮罩 + 扫描线），实现中心 ROI 与全画面多码联合检测（`BarcodeDetector` + 多轮白框擦除 `jsQR`），仅当唯一配对码稳定居中在框内连续 3 帧时自动配对，同框出现多个码时自动定格画面并叠加微信式圆角按钮供用户精确点击选择（配「重扫」恢复）。
  - **输入栏设备/时序胶囊化与同步重编 APK v0.23.0（[web/index.html](../src/frontend/web/index.html)、[web/styles.css](../src/frontend/web/styles.css)、[build.gradle.kts](../android/app/build.gradle.kts)）**：
    - 移除上方整行拉伸的 `.chat-context-bar`，改将 `设备`、`时序` 与 `工单` 收入圆角输入卡左下角的自适配紧凑胶囊按键内（透明 `<select>` 覆盖防长设备名撑宽闭合态按钮）；全工程版本递增至 `v0.23.0`（`versionCode = 24`）并重新编译安卓 APK 与刷新版本戳下载二维码。

## v0.22.0（2026-11-26）

- **用户要求原文**：
  > 你的下载二维码没更新，还是0.21.文档里记上这一条，记得更新apk

- **AI 具体实现**：
  - **安卓 APK 下载二维码版本戳与防缓存机制（[api.py](../src/frontend/api.py)、[console.js](../src/frontend/console/console.js)）**：
    - 在后端新增 `_read_built_apk_meta()`，读取 `app-debug.apk` 与同目录 `output-metadata.json` 中的 `versionName`/`versionCode` 与修改时间戳；`_build_connection_snapshot()` 据此生成带防缓存版本参数的新下载链接 `http://<IP>:8765/api/lan/apk?v=<ver>&b=<code>&t=<mtime>` 并编码为最新 `apk_qr_svg`，同步返回 `apk_version`、`apk_version_code` 与 `apk_up_to_date` 字段。
    - `GET /api/lan/apk` 强制输出 `Cache-Control: no-store, no-cache, must-revalidate, max-age=0` 与 `centripump-phm-v<ver>-b<code>.apk` 下载文件名，消除手机浏览器/扫码器沿用旧 `/api/lan/apk` 缓存包的问题；控制台 `renderMobileConnection()` 在二维码下方直接显示实时 APK 版本（`安卓 APK · v...`）及 `APK 下载` 完整版本链接，版本不一致时提示 `(需重编)`。
  - **版本同步重编 APK 与规范固化（[README.md](../README.md)、[frontend.md](../docs/frontend.md)、[build.gradle.kts](../android/app/build.gradle.kts)）**：
    - 在 [README.md](../README.md)、[docs/frontend.md](../docs/frontend.md) 与本文件顶栏规范明确写入「每次迭代同步递增 `versionCode`/`versionName` 并重编安卓 APK 刷新下载二维码」的硬性要求；同步将全系统与安卓客户端升级重编至 `v0.22.0`（`versionCode = 23`）。

## v0.21.0（2026-11-26）

- **用户要求原文**：
  > 1.首先这个界面会完全卡住进不去，根本没办法扫码，只能输入密钥。2.我说过了冗余的描述都是不需要的，什么给智能助理发消息，纯问答，回溯，连接pc端什么的都是无用信息。这个按钮是选什么的就是什么就行了，选项里，写选项的含义就行了，时序数据就写多少分钟以内就行了。我的前端skill不到位吗，规整一下，不要任何描述。首先应该先确定界面功能，然后确定排版和收纳，再然后确定按键风格，再然后确定触控反馈，小组件，细节优化。最后的最后才是给系统难以理解的地方加上一定量的描述。
  >
  > ->请通过程序内截屏，严格审查双端界面，完成更新。

- **AI 具体实现**：
  - **按六步流程升级前端设计预设与双端审查规范（`front_design/SKILL.md`）**：
    - 重整为「确定界面功能 → 确定排版与收纳 → 确定按键风格 → 确定触控反馈 → 小组件与细节优化 → 默认零描述（仅在必要处补字词级说明）」六步固定流程，并增加**程序内截屏视觉复查**强制条目。
  - **解决手机端连接卡死并内置离线扫码配对（[web/index.html](../src/frontend/web/index.html)、[web/app.js](../src/frontend/web/app.js)、[vendor/jsqr.js](../src/frontend/web/vendor/jsqr.js)、[MainActivity.kt](../android/app/src/main/java/com/centripump/phm/MainActivity.kt)、[api.py](../src/frontend/api.py)）**：
    - 移除无密钥启动时跨越 5 个网段（`1270` 次请求）的阻塞全扫逻辑与不兼容旧版 Android WebView 的 `AbortSignal.timeout`，改为 `fetchWithTimeout` + 单网段精确探测，并在无凭据时立即弹出非锁定可关闭的 `#auth-dialog`（含地址栏与一键「扫码」按钮）。
    - 本地捆绑离线 `jsqr@1.4.0` 解码库并完善安卓 `WebChromeClient.onPermissionRequest` 相机实时授权与 `centripump://pair` 链接解析，支持现场相机扫码与「相册」二维码图片识别，识别 `http://<IP>:8765/#k=<密钥>` 后自动填回地址与密钥并立即登录。
  - **按六步规范彻底去冗规整双端界面（[web/index.html](../src/frontend/web/index.html)、[web/styles.css](../src/frontend/web/styles.css)、[console/index.html](../src/frontend/console/index.html)、[console/console.css](../src/frontend/console/console.css)、[console/console.js](../src/frontend/console/console.js)、[build.gradle.kts](../android/app/build.gradle.kts)）**：
    - 删除欢迎引导段落、快捷提问填充条、显而易见的占位提示及「纯问答/回溯/连接PC端」冗余描述；手机端 `设备` 选「无」时自动隐藏 `时序` 选择器，选定设备后直出「无 / 5分钟以内 / 15分钟以内 / 30分钟以内 / 2小时以内」字面选项；修正提问 `<textarea>` 单行裁切高度，统一全端按钮 `:active` 按压缩放、`:focus-visible` 焦点环与触控热区，完成双端无头 Chrome 真实截屏复查并升级至 `v0.21.0`（`versionCode = 22`）。

## v0.20.0（2026-11-25）

- **用户要求原文**：
  > 小问题：1.点击待维修后工单不会立马切换状态，再点击也不会切回来，得手动刷新才行。2.是否选中含已消除没有明显的迹象，按钮没有变化。3.危机已经消除，但待维修还是显示有一个。4.手机端功能和pc端控制台类似，但是多一个和deepseek手机版类似的界面和智能助理交互，提供基础的文件上传，对话功能，还要记录好交互记录。只不过手机端是通过pc端获取数据和与智能助理交互。
  >
  > ->更新一下。

- **AI 具体实现**：
  - **修复 `待维修`/`解除屏蔽` 点击不立即切换与 `含已消除` 选中态无变化（[console.css](../src/frontend/console/console.css)、[console.js](../src/frontend/console/console.js)、[api.py](../src/frontend/api.py)）**：
    - 修正 `renderTickets` 内 `ticketsTbody.contains(document.activeElement)` 焦点守卫过宽问题，收窄为仅当焦点停留在 `INPUT` / `TEXTAREA` / `SELECT` 输入控件时才延迟轮询重绘，且 `updateIncidentStatus` 与人工上报表单透传 `?include_resolved=` 并在回调后立即 `{ force: true }` 重绘行与禁用态复原，点击即刻切换状态并回切。
    - 为 `.btn-secondary[aria-pressed="true"]` 增加高对比主题强调底色与边框阴影，同时将 `#toggle-resolved-btn` 文案随选中态切换为 `✓ 含已消除` / `含已消除`。
  - **修复危机恢复后 `待维修` 屏蔽残留计数（[incidents.py](../src/frontend/incidents.py)、[api.py](../src/frontend/api.py)）**：
    - `IncidentStore.resolve_open_scada_incident` 扩展为自动消除同设备 `source = 'SCADA_MONITOR'` 且状态为 `OPEN` / `ACKNOWLEDGED` / `MAINTENANCE_HOLD` 的系统报警（保留历史记录，不误清人工安全工单）；调整 `evaluate_and_latch_scada_incidents` 与 `_evaluate_sim_alerts`，使 `has_maintenance_hold` 仅在超限态抑制新发或升级报警，一旦测点恢复 `NORMAL` 立即自动消警并清零屏蔽计数。
  - **新增手机端代理接入契约与基础文件上传（[api.py](../src/frontend/api.py)、[MainActivity.kt](../android/app/src/main/java/com/centripump/phm/MainActivity.kt)）**：
    - 在 LAN 鉴权下暴露 `GET /api/alerts`、`POST /api/incidents`、`POST /api/incidents/{incident_id}/status` 与 `GET /api/scada/stream`（实时同步 PC 端真实库或测试工具双域数据与工单操作）。
    - 在 `DiagnoseSubmitRequest` / `FollowupTurnRequest` 新增 `attachments`（支持 `.txt` / `.csv` / `.log` / `.json` / `.md` 文本/CSV/日志上传、服务端归档保存与上下文解析，同时支持纯问答不绑设备 `GENERAL-QA`），并在安卓 `MainActivity.launchImageChooser` 放宽非图片 MIME 类型过滤使 APK 端可直接选择文本与 CSV 文件。
  - **重构手机端界面与 DeepSeek 移动版风格智能助理交互（[web/index.html](../src/frontend/web/index.html)、[web/styles.css](../src/frontend/web/styles.css)、[web/app.js](../src/frontend/web/app.js)、[build.gradle.kts](../android/app/build.gradle.kts)）**：
    - 整合底部三主视图 `助理` / `工单` / `设备`：`助理` 视图提供居首欢迎引导、设备与回溯时长可选上下文栏、多图与文本/CSV/日志附件条、IME 安全 Enter 发送（`isComposing || keyCode === 229`）以及基于 `<dialog class="Drawer">` 滚动吸附与状态监听的左侧滑出交互记录抽屉（实时检索、提醒筛选与一键新建/恢复多轮对话）；`工单` 与 `设备` 镜像 PC 控制台并支持触控缩放/拖动演化轴与纯数值黄红指标弹窗，版本升至 `v0.20.0`（`versionCode = 21`）。

## v0.19.0（2026-11-25）

- **用户要求原文**：
  > 1.像第一张图这种文本都是冗余。2.第二个，只要摆数值和名称就行了，是否危险，用黄红颜色标记吧。3.工具箱里选择设备也是没有意义的。4.工具箱的预设没有实际作用，是假的按钮。我希望的是点击预设更新掉历史数据，当前时间之类的数据。利用模拟的报警情况和数据进行测试。（但这不能基于对原有后端的破坏，你自己想办法解决，这么实现异常数据的注入和演化，以及异常数据结束后系统报警自动解除，但记载历史）5.演化轴放到中间缩放后不会自动演化。6.倍速演化工具没有用，去掉。

- **AI 具体实现**：
  - **精简界面冗余文本与纯数值黄/红指标卡（[protocol.py](../src/frontend/protocol.py)、[console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css)、[console.js](../src/frontend/console/console.js)）**：
    - 删除指标浮窗标题后缀（`— 专属实时指标`）与 `#cm-live-badge` 状态胶囊，缩减时间区间与卡片名称为精简标签，去掉图表 `(1s SSE)/(锁定)`、状态栏 `SSE 流式 · `、无报警态 `#tickets-status-pill` 及协议有效帧数冗余卡片。
    - 重写 `evaluateMetricSpec`，每格仅呈现「指标名 + 数值与单位」，危险分级全部通过黄（`.cm-cell.is-warn` 左 3px 琥珀条）/红（`.cm-cell.is-danger` 左 3px 红色条）显式标记。
  - **工具箱去冗与真实“注入→演化→报警→自动消警留史”场景引擎（[plant_simulator.py](../src/devtools/plant_simulator.py)、[devtools/server.py](../src/devtools/server.py)、[dev_workbench.py](../scripts/dev_workbench.py)、[api.py](../src/frontend/api.py)）**：
    - 移除工具箱内无意义的设备下拉选择框（直接作用于当前监测设备）与倍速控制器件/徽标，并将此前误读 `fm.code` / `tpl.template_id` 的键名统一修正为 `id`。
    - 在无头模拟器新增 `SCENARIO_PRESETS`、`VirtualPump._phase_queue`、`epoch` 变更推送与 `apply_scenario`：点击任意演进预设即将模拟时钟对齐至当前真实时间，重建当前设备近 2h 平稳基线 + 3m 渐变异常前导历史并按 1s/帧自动演进 25 帧严重峰值后平滑回到 `NORMAL`；不破坏生产端原有 `_evaluate_sim_alerts` 规则即自然触发 `WARNING` → `CRITICAL` → 稳态后自动消警并完整留存于 `sim_incidents.db` 历史；连接模拟器时自动同步 `X-PHM-Key` 且保持 `push_enabled=False`，确保外部 SIS/DCS/HSE 预设按钮亦能经公开接口真实触发与消警。
  - **修复演化轴放在中间缩放后的连续演化（[console.js](../src/frontend/console/console.js)）**：
    - 引入演进滞后量 `st.liveLagMs = st.latestMs - st.viewEndMs` 与非破坏性缓冲合并函数 `mergeSeriesPoints`：滚轮缩放不再关闭 `followLive`，保持演化轴位置固定并记下滞后量，每秒新帧到达时视窗与演化轴同步前推 1 秒并按需自动预取后续点位。

## v0.18.0（2026-11-25）

- **用户要求原文**：
  > 1.还是有问题，演绎轴会随着缩放改变位置。2.用前端设计技巧审视所有界面和子界面。3.测试工具悬浮窗改为一个圆按钮，工具箱的线画。
  >
  > ->完成更新

- **AI 具体实现**：
  - **彻底修复演化轴随缩放与演进位移（[console.js](../src/frontend/console/console.js)）**：
    - 修正 `attachChartInteractions` 滚轮缩放与 SSE `frame` 更新逻辑：当用户拖动演化轴离开最右端并指向特定分析时刻（`axisPinnedRight === false`）时，滚轮缩放严格以 `st.axisMs` 本身为不动点并固定像素比例（`ratio`），同步置 `followLive = false` 防止下一秒 SSE 强行将视窗右端拉回最新时刻；在 `followLive` 且用户钉住具体时刻期间，不再用 `axisRatio * spanMs` 反向覆盖 `st.axisMs`；左键平移同步记录 `origAxisMs`；右键「演化轴归位至最右端」在接近 `latestMs` 时可顺滑重接 1s 实时演进。
  - **全界面与子界面前端设计复查精简（[console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css)、[console.js](../src/frontend/console/console.js)、[web/index.html](../src/frontend/web/index.html)）**：
    - 剔除设备视图顶部常驻 `.interaction-hint` 提示栏与工单/设置/数据源卡片内冗余宣传文案，将「当前运行数据源」与「默认显示范围」合并为单卡单细线分隔结构，统一顶栏控件高度，并精简移动端回溯列表冗余选项。
    - 依据按需显隐与现场保留原则：空设备/空台账/空终端/空存档时隐藏空表格表头与无效动作按钮；工单行内输入工单号草稿实时缓存至 `appState.woDrafts`，并在焦点位于输入框时跳过 3 秒轮询 DOM 重建，避免打断输入。
    - 为模态弹窗补充 `overscroll-behavior: contain` 滚动穿透隔离、首字段或安全操作 `autofocus` 与 `closedby="any"` 坐标式外部点击降级关闭。
  - **测试工具重构为 48px 圆形线画工具箱按钮（[console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css)、[console.js](../src/frontend/console/console.js)）**：
    - 默认收敛为可拖动 `48×48px` 圆形按钮 `#simw-fab`（内嵌极简 2px/1.8px 单色线画工具箱 SVG 与迷你状态圆点 `#simw-fab-dot`，真实模式下严格隐藏），点击展开 1 层控制面板 `#simw-panel` 并支持随按钮位置自适应上下/左右展开、`Esc` 键与关闭按钮收起。

## v0.17.0（2026-11-25）

- **用户要求原文**：
  > 1.缩放要固定演化轴的位置不变，演化过程不应该被扰乱。2.默认显示范围要在设置中可调。3.指标计算大改，每个数据都需要自己的指标，这取决于在这个数据上什么计算是重要的，比如危险范围，增长速度，或者和其他有一些联动指标什么的，自行研究。4.测试模式下提供一个悬浮窗的测试工具，支持特定事件预设的切换，进行预定的数据异常报警处理。5.控制台和实际数据的解耦，有什么设备，设备提供什么数据，数据要计算什么指标都应该是接口方提供的配置，控制台提供协议读取这些配置，完成设置，而不是硬编码要提供什么数据。工单也是一样。
  >
  > ->完成更新。

- **AI 具体实现**：
  - **设备数据与工单协议彻底解耦（[protocol.py](../src/frontend/protocol.py)、[plant_simulator.py](../src/devtools/plant_simulator.py)、[api.py](../src/frontend/api.py)、[console.js](../src/frontend/console/console.js)）**：
    - 移除前端硬编码的 `CHANNELS` 与固定工单表头；接口方在设备清单及序列接口返回声明式 `channels` 协议（含分组、`danger_zones` 危险区与 `metrics_spec` 指标算子清单），工单接口返回 `schema`（列定义 `columns` 与空状态文案）及每条记录 `available_actions` 权限；控制台完全按协议动态生成通道筛选按钮、曲线卡片、工单表头与处置按钮。
  - **通道专属工程指标实时计算引擎（[protocol.py](../src/frontend/protocol.py)、[console.js](../src/frontend/console/console.js)）**：
    - 为 8 路泵组参数声明各自差异化的 `metrics_spec` 与危险区间，前端内置通用表达式引擎实时运算当前演化轴区间：危险红线裕度与触警 ETA 倒计时、驱/非驱端轴承温差、振动冲击波峰比（Crest Factor）与驱/非驱不平衡比、**温振耦合劣化度**、**吸入汽蚀风险指数（压-振-流联动）**、扬程压差 `ΔP`、阻力比 `ΔP/Q`、压力/流量脉动波动系数、`kW` 有效水力功率与电机-水力能效比指数。
  - **缩放保护实时演化与固定演化轴（[console.js](../src/frontend/console/console.js)）**：
    - 实时演进模式下滚轮缩放保持 `followLive = true` 不被中止，演化轴严格保持当前比例（或右端锁定）不变，并自动按需无损回填左侧历史点；锁窗模式下围绕演化轴坐标本身缩放，保证演化轴屏幕位置纹丝不动。
  - **默认显示范围设置持久化（[ops_store.py](../src/frontend/ops_store.py)、[api.py](../src/frontend/api.py)、[console/index.html](../src/frontend/console/index.html)）**：
    - 新增 `default_window_minutes` 配置项（1–1440 分钟）及 `POST /api/console/settings/display` 接口，提供 `5分钟 / 15分钟 / 1小时 / 6小时 / 12小时` 快捷胶囊与自定义数值保存。
  - **测试模式专属可拖动悬浮控制窗（[console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css)、[api.py](../src/frontend/api.py)）**：
    - 仅当 `data_source_mode === "SIMULATOR"` 时显现可拖动、可收起的 `#sim-floating-widget`（`REAL` 模式下严格隐藏），通过回环代理 `POST /api/console/settings/simulator/action` 直接在控制台内一键切换模拟倍率（`0/1/5/30x`）、泵组预设故障（`NORMAL` / `BEARING_DRY` / `CAVITATION` / `OVERLOAD` / `SEAL_LEAK` / `STOPPED`）、外部 SIS/DCS/HSE 预设报警触发/消除及重置 12h 现场。

## v0.16.0（2026-11-25）

- **用户要求原文**：
  > 1.实时跟随区间，进一个点，退一个点。2.首次拉历史 + SSE 增量推每秒新帧。3.计算指标弹窗实时显示，计算当前演化轴的数据，增加一根演化轴，可以拖动放置。4.奇偶图一定要改掉。

- **AI 具体实现**：
  - **彻底消除奇偶采样相位闪烁（[plant_simulator.py](../src/devtools/plant_simulator.py)、[incidents.py](../src/frontend/incidents.py)）**：
    - 将原始曲面上限提升至 `1200` 帧（15 分钟 1 秒/帧共 `901` 帧全量无损展示），超过阈值时切换为 **绝对整点时间戳对齐的 M4 降采样算法**（按绝对整点秒数分桶并保留首尾及极值点），窗口平移 1 秒时历史桶与形状完全稳定不变，配合控制台客户端 **阻尼防抖 Y 轴量程**，彻底根治历史波形锯齿乱晃与奇偶帧交替闪烁。
  - **首次全量历史 + SSE 增量流式“进一点退一点”（[api.py](../src/frontend/api.py)、[devtools/server.py](../src/devtools/server.py)、[console.js](../src/frontend/console/console.js)）**：
    - 在无头模拟器新增 `GET /api/sim/delta` 与 `GET /api/sim/stream`，在控制台后端新增 `GET /api/console/scada/stream`（兼容真实数据库与测试工具双域增量推帧）。
    - 前端彻底废除 1 秒周期全量重拉；切入设备视图时仅发 1 次历史请求构建内存滑窗，随后通过浏览器 `EventSource` 长连接每秒接收 1 帧新数据并裁掉左端滑出视窗的旧点（进一帧、退一帧）。
  - **每图可拖动「演化轴」与非模态实时计算指标浮窗（[console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css)、[console.js](../src/frontend/console/console.js)）**：
    - 每张通道图自带可自由左右拖动的竖直 **「演化轴」** 手柄（默认停靠右端“现在”，可拖放至窗口内任意分析时刻，右键菜单支持归位与同步全部图范围+演化轴）。
    - `#channel-metrics-dialog` 升级为右上角非模态实时计算浮窗：左键单击任意曲线即打开实时计算，严格基于当前图表 **`[视窗起点, 演化轴时刻]`** 统计演化轴瞬时读数、有效样本数、趋势斜率、均值/中位数、最值（含时刻）、标准差、极差、CV% 与越限统计；拖动演化轴时 60fps 即时刷新，实时模式下随 SSE 新帧每秒滚动重算。

## v0.15.0（2026-11-25）

- **用户要求原文**：
  > 1.冗余了，直接点击前面那个当前设备进行切换就行了。2.前端界面有点丑，修改一下，子弹窗甚至是透明的，设置里有的字在浅色环境里看不清。3.配置真实接口没有做，而且目前真实接口和测试工具的数据是一模一样的，不要偷懒啊。4.测试工具不需要界面了，用不到，做好测试工具的文档就行了。
  >
  > ->完成更新再向我汇报。

- **AI 具体实现**：
  - **测试工具无头化与完整文档（`src/devtools/`、`scripts/dev_workbench.py`、[docs/simulator.md](../docs/simulator.md)）**：
    - 彻底移除 `src/devtools/static/` 前端页面与 `--window` 启动项，将 `scripts/dev_workbench.py` 重构为默认 `1.0x`（1 秒/帧）运行的无头平行模拟器；扩展 `VirtualPlantSimulator` 增加独立的 `/api/sim/devices`、`/api/sim/series` 与 `/api/sim/channel-metrics` 只读查询接口，并在新文档 [docs/simulator.md](../docs/simulator.md) 完整记录启动命令、故障注入与速率控制指令。
  - **严格双域隔离（`src/frontend/api.py`）与完整真实接口配置（`ops_store.py`、`console/`）**：
    - 在后端新增独立 `sim_incidents.db`（`sim_incident_store`），`SIMULATOR` 模式下 `/api/console/devices`、`/api/scada/series`、`/api/scada/channel-metrics` 与 `/api/console/alerts` 全部直连模拟器接口与模拟报警库，彻底不再往生产 `scada.db` 与 `device_registry` 写入任何模拟数据；`REAL` 模式严格只读取真实设备与真实库，实现双域数据零交叉。
    - 补全「设置 → 真实数据接口」配置能力（[api.py](../src/frontend/api.py) 与 [ops_store.py](../src/frontend/ops_store.py) 中 `SettingsStore`）：支持**外部时序数据库对接**（连接测试、设备自动发现与一键批量导入同步 `/api/console/settings/real-interface/db-probe` & `/db-import`）、**外部 HTTP 接口定时拉取**（可配置 URL、鉴权头/令牌、轮询秒数与后台定时采集 `/api/console/settings/real-interface/http`）及独立真实设备台账管理，并在界面上与测试工具面板互斥显示。
  - **修复控制台透明弹窗、浅色对比度与设备头去重（[console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css)、[console.js](../src/frontend/console/console.js)）**：
    - 补全并闭环 [console.css](../src/frontend/console/console.css) 全部语义 CSS 变量，消灭导致弹窗/右键菜单透明及浅色模式字体发淡的未定义变量，重构按钮胶囊、卡片层次、阴影与高对比配色。
    - 去除设备视图中多余的“设备”文本与重复状态胶囊/位号，改为直接点击带状态灯的紧凑设备切换框（`位号 · 设备名`）+ 单条不重复的时刻与帧数读数。

## v0.14.0（2026-11-25）

- **用户要求原文**：
  > 只需要两个界面就够了，1.一个工单界面，如果没有报警就无工单，如果有工单就按照列表形式展示（提供设备信息，位置信息，严重程度和错误分类，还有上报者）。上报的工单可以通过填入工单号，然后点击清除。系统自动报警可以在系统恢复后自动消除。工单都可以挂上待维修进行屏蔽。2.设备界面，选择设备观看数据时序图，单击单个数据图还可以查看该数据图相关的各项计算指标。3.可以滚轮缩放每个数据图，左键拖动展示范围，右键提供同步功能，一键将其他所有数据图同步至当前范围，如果某数据图在该范围没数据，那该范围就应该是一片空白背景。（数据图每一秒一动）4.系统可以选择切换数据接口和测试工具，选择接口需要手动完成配置，选择测试工具则会自动寻找某个范围内是否存在测试工具，由测试工具完成模拟数据接入。5.提供一个设置界面，做真实数据和测试工具的选择，以及和手机等终端设备的连接，智能助理由后台管理，手机终端通过和控制台建立连接进行使用。
  >
  > ->完成更新，再给我看看最新的界面树状图，

- **AI 具体实现**：
  - **重构 PC 控制台为极简 2 主界面（`工单` + `设备`）+ `设置` 面板（`src/frontend/console/`）**：
    - 顶栏保留 `工单`（含活跃未屏蔽计数徽标）、`设备`、`数据源状态条`、`声音开关`、`浅色/深色` 与 `设置` 按钮。
    - **工单界面（`#pane-tickets`）**：无报警时展示“当前无报警工单”；有工单时表格展示 **设备信息（可点击跳转曲线）、位置信息、严重程度、错误分类/现象、上报者、状态与处置操作**。支持人工/外部上报工单在行内填入工单号后点击 **清除**（`RESOLVED`），支持任意报警挂载 **待维修屏蔽**（`MAINTENANCE_HOLD`，抑制同设备新报警与红点提示音）；系统自动报警（`SCADA_MONITOR`）在实时监测恢复 `NORMAL` 后**自动消除**（[incidents.py](../src/frontend/incidents.py) 中 `evaluate_and_latch_scada_incidents` 与 `resolve_open_scada_incident`）。
    - **设备界面（`#pane-devices`）**：默认自动跳过 0 点设备选中活跃泵，按 1 秒周期刷新实库并推动 `跟随实时` 曲线每秒演进（配合平行模拟器 `1x` 1 秒/帧节拍）。每张通道曲线图拥有独立视口：支持**滚轮以指针为锚点缩放**、**左键拖动平移范围**（落入无数据时段严格呈现纯粹空白画布背景，`exact_window=true`）、**左键单击弹出该图当前范围完整计算指标**（`GET /api/scada/channel-metrics` 计算样本数、均值、中位数、极值、标准差、CV%、趋势斜率及越限统计）以及**右键菜单一键将全部数据图同步至当前范围**。
    - **设置界面（`#pane-settings`）**：提供 **数据接入**（`真实数据接口` 手动台账/外部库配置 vs `测试工具` 指定端口范围 `8768–8778` 自动扫描 `GET /api/sim/ping` 并一键绑定推流，`SettingsStore` 持久化于 `ops.db`）、**手机终端连接**（配对与 APK 二维码、密钥管理、在线终端踢除）与 **智能助理后台**（后台引擎状态、手机端诊断存档查阅与系统日志导出）。
  - **升级平行外部现场模拟器（`src/devtools/`）**：增加设备安装位置 `location`、1 秒/帧 `1x` 物理演进节拍与只读探测端点 `GET /api/sim/ping`（零导入生产模块或数据库）。

## v0.13.0（2026-11-24）

- **用户要求原文**：
  > 这么做不行，1.开发者工具应该做成另一个平行的小工具，用模拟数据伪装成实际接口。哎为什么你总是没办法把事情做好呢，我这几天提了无数的意见，做的还是这么烂。毫无实用性可言。
  >
  > ->总之再修改一下，修改完之后用前端设计skill审视一下界面。是否有冗余描述，冗余按钮，重要的按钮是否放在最表层。其次不要加调色板了，我一个工业软件要这么花哨干嘛。

- **AI 具体实现**：
  - **彻底重构为平行外部现场接口模拟器（`src/devtools/`、`scripts/dev_workbench.py`、`scripts/run_typical_cases.py`）**：
    - 删除原先强绑定生产内部样本源库、带“注入”思维的 `src/devtools/replay_engine.py`，新建纯独立物理现场仿真器 [plant_simulator.py](../src/devtools/plant_simulator.py)（`VirtualPump` 与 `VirtualPlantSimulator`），零导入 `src.frontend.*`、零触碰 `scada.db` / `ops.db` / `incidents.db` 或 `/api/console/*`。
    - 模拟器作为平行外部现场运行，维护自身独立的模拟厂区历史数据库 `data/sim_plant_historian.db`（表 `scada_telemetry`，冷启动自动预生成 `2026-11-23T18:00:00 ~ 2026-11-24T06:00:00` 12 小时两台虚拟泵基线，完美契合生产端数据库拉取最小 9 列+`device_id` 契约），并仅以标准公开 HTTP 客户端身份持 `X-PHM-Key` 调用 `POST /api/scada/ingest`、`POST /api/incidents/ingest` 与 `POST /api/incidents/{id}/resolve`。
    - 重写 [devtools/server.py](../src/devtools/server.py)、[dev_workbench.py](../scripts/dev_workbench.py) 与模拟器极简界面 `src/devtools/static/`（`GET /api/sim/state`、`POST /api/sim/action`），支持随时切换 6 种运行工况（正常稳态 / 轴承干磨 / 吸入汽蚀 / 口环过载 / 机封微渗 / 切泵停机）、节拍加速（`0x / 1x / 5x / 30x`）、单步推进、补推 12h 历史、发送/消除外部 SIS 联锁报警及仅重置模拟库。
    - 迁移 [run_typical_cases.py](../scripts/run_typical_cases.py) 直接由 CSV 写入基准库，解除对 `src.devtools` 的依赖。
  - **全面去除花哨调色板，统一克制工业灰蓝配色（`src/frontend/web/`、`src/frontend/console/`）**：
    - 精简 [tokens.css](../src/frontend/web/tokens.css) 与 [themes.js](../src/frontend/web/themes.js)，删除全部成对调色板、OKLCH 衍生色与色相取色器引擎，仅保留中性石板灰蓝浅色/深色/跟随系统三档主题（钢蓝强调 `#2b547e` / `#6ba3d6` 与报警红 `#c93b2b`）。
    - 移除手机端 `#settings-dialog` 中的 `#palette-presets` 与 `#palette-hue-panel`，移除 PC 控制台设置弹窗及 `#open-settings-btn` 改为顶栏一键 `深色/浅色` 切换（`#theme-toggle-btn`）。
  - **按 `front-design` 规范审视并精简界面，补齐设备删除与零点空设备自动避让（`ops_store.py`、`telemetry_store.py`、`incidents.py`、`api.py`、`console/`、`web/`）**：
    - 新增 `DELETE /api/console/devices/{device_id}?purge_telemetry=false` 接口与台账行内 `删除` 按钮，支持安全删除历史占位设备并可选清空其测点与报警水位线，同步记入 `DEVICE_DELETED` 审计日志。
    - 控制台 SCADA 视图：用户未主动点选时自动跳过 `0 点` 占位设备选中首台活跃有数设备；去除冗余的 `演绎左端规则` 下拉、重复的 `当前泵台账` 按钮、顶栏重复计数与 0 点时的空指标占位条，将高频 `填写工单`（`#scada-workorder-btn`）提升至 0 层；精简提示横幅、时间轴说明与手机端冗余按钮。
    - 控制台报警与其它视图：精简为 4 格核心 KPI（严重、警告、在修工单、实时测点），将报警来源/级别筛选收紧为紧凑下拉，在 0 层直出 `新建工单`（`#alerts-create-wo-btn`）与 `安全员上报`，并删除依赖轮询的冗余 `刷新列表` / `刷新终端列表` 按钮。

## v0.12.0（2026-11-24）

- **用户要求原文**：
  > 总而言之，开发时使用的小手段和实际运行的后端和控制台需要区分。你自行思考，控制台和后端是否已经是一台可以用于实际生产的监测管理系统了，它是否可以在某个符合现实的环境接入后真正进行工作，产出价值，基本上没有bug，完整的日志和更新记录，提供了各项必要的功能，比如设备的记录表，设备的时序数据库，连接各个数据库接口，从设备数据库同步数据，报警信息点击查看。而开发时的小手段则是另外一码事，用于注入数据，进行各种测试和模拟。
  >
  > <-假设你是一个工程师，早上过来上班，先检查控制板，当前是否有数值报警或者其他安全员的未处理报警，如果没有的话，打开SCADA数据面板查看数据，现在是早上6点，调节一下时间，查看从昨晚6点下班到现在12个小时的数据图，发现一切正常。然后去做其他杂活，日常的检查之类的。突然系统报警，回来查看控制台，发现已经出现了报警，和设备号，赶忙赶到现场。使用智能助理，完成排查和维护，看着数据恢复正常，系统正常运转，写好工单，数据库留档，填入工单号消除控制台的警报。
  >
  > ->告诉我你假设和依赖的外部环境接口是怎么样的（尽可能少和简单），告诉我开发者工具怎么用，这么接入测试数据。

  > 12 小时夜班回溯交互，你这个也太死板，我的核心意思是要可自主选择数据显示范围，分为查看和演绎模式，查看模式下选定范围就不变，演绎模式的右端点必须是现在，左端点也自选。
  >
  > 我目前是希望你自行探索必要的功能，实现一个真正的监测管理系统。不要这么死板，你觉得需要哪些功能就加，即使我没说，思维人性化一点，泛化一下。

- **AI 具体实现**：
  - **设备台账扩展、单机差异化阈值、运行挂牌模式与上游设备数据库连接器（`src/frontend/db_connector.py`、`ops_store.py`、`telemetry_store.py`）**：
    - 新建生产级外部数据库连接器 [db_connector.py](../src/frontend/db_connector.py)：支持本地 SQLite 路径及 SQLAlchemy 标准连接串（`sqlite:///`、`postgresql://`、`mysql+pymysql://`），提供连接探测 `probe_upstream_database`、最小 9 列契约增量拉取 `sync_device_from_upstream`（仅强制要求 `timestamp` + 8 路浮点传感器列，`device_id`/`operating_state`/`alarm_code` 均可缺省自动补齐；首次无游标时默认拉取最近 12 小时窗口，后续严格按 `> sync_cursor_ts` 增量同步）及后台守护调度器 `DeviceDbSyncManager`。
    - 升级 [telemetry_store.py](../src/frontend/telemetry_store.py) 将批量幂等查询按 400 条分块执行，消除多小时（如 8,640+ 帧）大窗口同步时的 SQLite 绑定参数上限报错。
    - 升级 [ops_store.py](../src/frontend/ops_store.py) 中 `DeviceRegistryStore`：新增运行模式 `operational_mode`（`ACTIVE` 正常监测 / `MAINTENANCE` 检修挂牌抑警 / `STANDBY` 备用停机抑警）、单机阈值覆盖 `threshold_overrides_json`、以及上游数据库同步配置与最近同步状态记录。
  - **通用双模式时序探索引擎（实时演绎 `live` vs 区间查看 `inspect`）（`src/frontend/incidents.py`、`api.py`、`console/`、`web/`）**：
    - 在 [incidents.py](../src/frontend/incidents.py) 实现智能时间解析 `parse_smart_bound`（支持完整 ISO、`MM-DD HH:MM`、跨午夜自动回推 `HH:MM[:SS]` 与 `-6h`/`-45m`/`-2d` 相对偏移）与双模式窗口解析 `resolve_series_window`：
      - **实时演绎模式（`mode="live"`）**：右端点严格锁死当前实库最新帧（“现在”，随轮询自动向右推进），左端点由用户完全自主决定（可任意指定左端时刻如 `18:00` / 拖动缩略轴左把手，或输入任意 `N × 分钟/小时/天` 跨度）。
      - **区间查看模式（`mode="inspect"`）**：左右端点 `[start_time, end_time]` 全部锁定，后台新数据入库或轮询绝不改变选定范围；支持全库时间轴双把手缩略导航条（含故障红点标记）、主图鼠标拖拽框选放大、`◀ / ▶` 平移、`缩小 2×`、`全库`、8 通道联动十字游标及采集中断缺口断线绘制。
    - 手机与安卓端 [web/index.html](../src/frontend/web/index.html)、[web/app.js](../src/frontend/web/app.js) 同步升级为 `实时演绎` / `区间查看` 双模式时序探索控件。
  - **报警锁存、点击查看报警详情、维修工单全生命周期与凭完工单强制消警闭环（`src/frontend/ops_store.py`、`incidents.py`、`api.py`、`console/`、`web/`）**：
    - 在 [incidents.py](../src/frontend/incidents.py) 实现 `evaluate_and_latch_scada_incidents` 与 `scada_alarm_watermarks` 水位线表：SCADA 实时越限自动锁存写入 `plant_incidents`，即使现场排障后实时测点恢复稳态正常，未处理报警仍保持在列并标注 `实时测点已恢复正常`；控制台顶部新增新报警横幅与可选提示音，点击任意报警行弹出完整详情窗（展示触发峰值快照 vs 当前实时读数、关联工单与一键跳查触发窗口）。
    - 在 [ops_store.py](../src/frontend/ops_store.py) 新增 `WorkOrderStore`（`ops.db#work_orders`），支持 PC 控制台与手机现场端创建/完工归档维修工单（`WO-YYYYMMDD-NNN`，支持 `IN_PROGRESS` 在修自动签收关联报警、`COMPLETED` 完工自动抓取修后正常 SCADA 读数快照及 CSV 导出）。
    - 在 [api.py](../src/frontend/api.py) 强制执行控制台消警门禁：`POST /api/console/incidents/{id}/status` 置为 `RESOLVED` 时必须校验同设备下状态为 **`COMPLETED`** 的有效 `work_order_id`，并在消警后推进该设备报警水位线，杜绝历史尖峰重复误报且不影响后续新发故障触发。
    - 修复 [console.css](../src/frontend/console/console.css) 原有多余右花括号语法缺陷，扩展 PC 控制台为八视图（新增 `设备台账` 与 `维修工单` 专页及态势页全厂泵群实时健康矩阵）。
  - **独立开发工作台双通道升级、版本更新与全量验证（`src/devtools/`、`tests/`、`android/`）**：
    - 升级 [replay_engine.py](../src/devtools/replay_engine.py)、[server.py](../src/devtools/server.py) 与工作台前端：新增 `shift_handover_2026_11_24` 全班次演练源库（`2026-11-23 18:00 ~ 2026-11-24 08:00`）、`0~1440` 分钟任意预填历史跨度、`normal_recovery` 修后稳态恢复帧，以及 `http_push`（直推 `/api/scada/ingest`）与 `upstream_db`（写入模拟上游设备库 `data/dev_upstream_device.db` 并支持一键绑定控制台自动拉取）双测试通道。
    - 版本号递增至 **`0.12.0`**（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`android/app/build.gradle.kts` `versionCode = 13`），扩充全套单元与集成测试并重编调试版安卓 APK。

## v0.11.0（2026-11-24）

- **用户要求原文**：
  > 总而言之，开发时使用的小手段和实际运行的后端和控制台需要区分。你自行思考，控制台和后端是否已经是一台可以用于实际生产的监测管理系统了，它是否可以在某个符合现实的环境接入后真正进行工作，产出价值，基本上没有bug，完整的日志和更新记录，提供了各项必要的功能。而开发时的小手段则是另外一码事，用于注入数据，进行各种测试和模拟。
  >
  > ->认真完成，我会审阅。

- **AI 具体实现**：
  - **彻底解耦生产运行时与开发仿真注入边界**：
    - 删除 `src/frontend/scada_collector.py`，新建纯生产遥测模块 [telemetry_store.py](../src/frontend/telemetry_store.py)（含物理上下限与 `math.isfinite` 有限数值校验、原子幂等 upsert、以及基于真实截止时间的留存裁剪 `prune_telemetry_older_than`）；`create_app()` 启动时**绝不清空** `scada_telemetry`，也不再自动挂载或回放任何示例 CSV/源库，彻底移除 `/api/presets`、`/api/console/devtools`、`/api/console/collector` 与 `?window=` 静态 CSV 回退，默认 `PHM_CHECKPOINT_DB` 修正为 `data/checkpoints.db`。
    - 新建完全独立的开发测试包 `src/devtools/`（[replay_engine.py](../src/devtools/replay_engine.py)、[server.py](../src/devtools/server.py) 与 `static/`）及启动器 [dev_workbench.py](../scripts/dev_workbench.py)（默认仅监听 `127.0.0.1:8769`）。工作台以真实外部客户端身份经 `POST /api/scada/ingest` 与 `POST /api/incidents/ingest` 向运行中的生产后端推流样本库、调速/单步、注入测试报警与故障尖峰，且仅在确认为本机回环目标时允许本地开发库清理。
  - **补齐生产级运维审计、台账鲜活度与持久化安全机制**：
    - 新建 [ops_store.py](../src/frontend/ops_store.py) 提供持久化审计表 `AuditStore`（`ops.db#audit_logs`）、泵组资产台账 `DeviceRegistryStore`（记录 `last_ingested_at`/`ingested_frames` 并自动判定 `ONLINE`/`DELAYED`/`SILENT`/`NO_DATA` 鲜活度）与滚动日志文件尾部读取 `tail_app_log`。
    - 升级 [incidents.py](../src/frontend/incidents.py) 支持报警签收/消除处置人及备注持久化（平滑 `ALTER TABLE` 兼容既有库）与 UTF-8 BOM CSV 导出；升级 [lan.py](../src/frontend/lan.py) 支持 `MobileSessionTracker` SQLite 持久化（终端强踢封禁跨重启有效）；[api.py](../src/frontend/api.py) 全链路接入 `get_logger` 与 `log_context`，新增请求耗时/异常日志中间件、任务缓存容量裁剪、`SCADA_MONITOR` 跃迁审计及 `/api/console/devices`、`/api/console/archives*`、`/api/console/logs`、`/api/console/system` 与 CSV 导出接口。
  - **重塑纯生产 PC 控制台与移动端界面**：
    - 重构 [console/index.html](../src/frontend/console/index.html)、[console.css](../src/frontend/console/console.css) 与 [console.js](../src/frontend/console/console.js) 为六视图生产控制台（`态势与报警`、`SCADA 时序`、`诊断存档`、`手机连接`、`手册文档`、`系统与日志`），移除全部模拟/测试模板按钮并补齐设备自动刷新、报警转入跟踪、签收/消除备注弹窗与 CSV 导出。
    - 更新 [web/index.html](../src/frontend/web/index.html) 与 [web/app.js](../src/frontend/web/app.js) 移除 `载入典型工况` 与模拟文本，增加真实设备列表与鲜活度展示。
  - **版本、文档与全套测试**：
    - 版本号递增至 **`0.11.0`**（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`android/app/build.gradle.kts` `versionCode = 12`），同步更新 `docs/frontend.md`、`docs/logging.md`、重写 `tests/test_frontend_api.py` 与 `tests/test_pc_console.py` 并新增 `tests/test_dev_workbench.py`，重编 `app-debug.apk`。

## v0.10.0（2026-11-23）

- **用户要求原文**：
  > 1.把初始演化时间，数据库选择，清空数据，调节演化速度做成开发者工具。

- **AI 具体实现**：
  - **重构采集器为多源库、任选初始时间与变速可控引擎（`src/frontend/scada_collector.py`、`src/frontend/incidents.py`）**：
    - 在 `BUILTIN_SOURCE_SPECS` 接入仓库现有 5 套时序源库（`2026-09-15` 全天多故障综合库、`2026-09-13`/`14` 机械密封退化库、`2026-11-17` 轴承干磨 30m 速演库、`2026-09-13` 早班 2h 片段库）并自动发现 `data/sources/*.db` 自定义库；新增 `switch_source` 按需物化源库并切换主采集设备。
    - 取消 `06:00–18:00` 固定框限，新增 `configure_initial_time`（支持源库内任意初始演化时间、快捷场景点与起始预填时长，并在后续每次周期清空重采保持生效）；新增 `set_speed`（`0x 暂停` / `0.5x~60x` 即时通过 `_wake_event` 唤醒后台线程调整 `tick_interval_sec` 与 `frames_per_tick`）、`step_frames`（单步推进）、`clear_only`（置空实时表并暂停写入）与 `IncidentStore.clear_all`。
  - **新增开发者工具专页与接口，移动端同步跟随（`src/frontend/api.py`、`src/frontend/console/`、`src/frontend/web/app.js`）**：
    - 在 [api.py](../src/frontend/api.py) 新增本机回环专享 `GET/POST /api/console/devtools`，集中支持 `switch_source`、`set_initial_time`、`set_speed`、`set_clear_interval`、`clear_restart`、`clear_only`、`clear_incidents` 与 `step_frames`；`/api/telemetry` 与 `/api/scada/series` 默认动态追踪 `collector.device_id` 并兼容 `clear_only` 空库（返回 `200` 与 `raw_points: 0`）。
    - 在 PC 控制台 [console/index.html](../src/frontend/console/index.html) 左侧导航底栏新增专属**开发者工具**视图 `#pane-devtools`（四大分节：数据库选择、初始演化时间与清空周期、调节演化速度与单步推进、清空数据），精简 `SCADA 时序` 顶栏保留实时摘要与直跳入口；PC 控制台与手机/安卓端 [app.js](../src/frontend/web/app.js) 均按后端 `collector.ui_refresh_ms` 动态调整轮询节拍并自动跟随源库切换后的激活设备。
  - **测试、版本升级与 APK 重编**：
    - 版本号递增至 **`0.10.0`**（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`src/frontend/console/index.html`、`android/app/build.gradle.kts` `versionCode = 11`），在 `tests/test_pc_console.py` 新增 `test_devtools_source_switch_initial_time_speed_and_clear_modes` 全面验证回环隔离、多源切换、任意初始时间、倍速/单步与三种清空动作，并重编 `app-debug.apk`。

## v0.9.1（2026-11-23）

- **用户要求原文**：
  > 你偷懒了吗，这根本就没动静啊，

- **AI 具体实现**：
  - **排查并彻底清理实时库中历史演示残留设备（`src/frontend/scada_collector.py`、`src/frontend/api.py`、`src/frontend/incidents.py`、`scripts/run_demo.py`）**：
    - 定位根因：用户截图显示的 `00:30:00` / `361 点` / `85.5℃` 系历史演示脚本留存在 `data/scada.db` 中的静态设备 `PUMP-DEMO-BEARING-01`；`clear_and_restart()` 仅清空了 `PUMP-IS100-80-160-01`，且 `list_scada_devices()` 按字母序把 `PUMP-DEMO-BEARING-01` 排在首位导致控制台默认停在静态死设备上。
    - 修复：`ScadaCollectorService.clear_and_restart` 新增 `purge_all: bool = False`，在服务端启动与控制台点击“立即清空重采”时对 `scada_telemetry` 执行全表清理；`list_scada_devices()` 固定将主力采集设备 `PUMP-IS100-80-160-01` 排在首位；`scripts/run_demo.py` 在 `main()` 默认隔离写入 `data/demo_scada.db`，避免再次污染 `data/scada.db`；HTTP 中间件为 HTML/JS/CSS 响应加挂 `Cache-Control: no-store, max-age=0`。
  - **双端示波器自适配纵轴与左起 5 秒实时扫掠渲染（`src/frontend/console/`、`src/frontend/web/`）**：
    - 新增 `computeAdaptiveYBounds`，稳态阶段按真实波动微幅自动缩放纵轴（而非强制被 80℃ 红线拉扁成直线），接近或越线时自动把预警/停机虚线纳入视口；将清空后前 60 秒横轴设为左起实时推进窗口（每 5 秒向右延伸一节并渲染末端圆点），并在每张曲线下方增设起止时刻与帧数刻度条 `.chart-axis-row`；同步修复残留设备清除后 `populateDeviceSelector` 自动切回现存首台设备。
  - **回归验证、版本更新与 APK 重编**：
    - 版本号递增至 `0.9.1`（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`src/frontend/console/index.html`、`android/app/build.gradle.kts` `versionCode = 10`），增补 `tests/test_pc_console.py` 对主设备首位排序、`clear_restart` 全表清除残留设备与 `no-store` 缓存头的断言，并重编 `app-debug.apk`。

## v0.9.0（2026-11-23）

- **用户要求原文**：
  > 我的意思不是循环，而是系统应该有真实的获取时序数据的机制，只不过我们这里是从数据库里获取，而且每隔一段时间清空，然后重新读取。如果你确实是这么做的那就没问题，不然就改一下，这还是很重要的。

- **AI 具体实现**：
  - **新建真实 SCADA 时序采集、周期清空重采与外部网关入库引擎（`src/frontend/scada_collector.py`）**：
    - 解耦“上游源数据库（`data/scada_source.db`，首次启动由 CSV 自动装载）”与“业务实时表（`data/scada.db` 中的 `scada_telemetry`）”。取消虚构过滤时钟 `SimClock`，改为后台采集线程 `ScadaCollectorService` 每隔 5 秒真实执行一次源库 `SELECT` 并 `INSERT` 新帧写入 `scada_telemetry`。
    - 启动时及每当达到设定清空周期（默认 12 小时 `06:00–18:00`，可在控制台切至 `5m / 15m / 30m / 1h / 12h`）或游标抵达终点时，真实执行 `DELETE FROM scada_telemetry` 清空该设备在实时表的数据并重新从 `06:00:00` 逐帧采入。
    - 实现标准实时入库函数 `ingest_scada_frames` 与 `POST /api/scada/ingest`，支持真实传感器 / PLC / OPC-UA / MQTT 网关直接推送帧至 `scada_telemetry`（自动补全 ISA-5.1 报警码与运行状态）。
  - **全系统改回实库直查（`src/frontend/incidents.py`、`src/frontend/api.py`、`scripts/run_typical_cases.py`）**：
    - `list_scada_devices`、`query_device_scada_series`、`scan_scada_active_alerts`、`/api/telemetry` 与 `/api/scada/series` 全部直接扫描实时表 `scada_telemetry` 中的真实在库数据；`/api/health` 区分返回 `live_scada_points`（实库帧数）与 `source_scada_points`（源库帧数）。
    - 手工/实时 `POST /api/diagnose` 固定以 `telemetry_uri = ""` 直查 `scada_telemetry`；仅显式选择典型工况演示预设（`preset_id`）时回放预设 CSV，`scripts/run_typical_cases.py --source sqlite` 独立使用 `data/scada_benchmark.db` 避免与实时库周期清空冲突。
    - 控制台时钟接口替换为采集器控制接口 `GET /api/console/collector` 与 `POST /api/console/collector`（支持 `clear_restart` 立即清空重采、`set_interval`、`seek` 游标回填与 `poll_once`）。
  - **双端 UI 与单点绘制完善、测试与 APK 同步**：
    - 更新手机/安卓端（`src/frontend/web/`）与 PC 控制台（`src/frontend/console/`），展示真实在库帧数与清空重采次数，PC 控制台新增清空周期切换与“立即清空重采”按钮，并完善清空重采初期仅 `1` 帧在库时的单点水平线+圆点 SVG 绘制与悬停防除零。
    - 递增版本号至 `0.9.0`（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`android/app/build.gradle.kts` `versionCode = 9`），重编 `android/app/build/outputs/apk/debug/app-debug.apk`，并在 `tests/test_pc_console.py` 与 `tests/test_frontend_api.py` 增补真实入库行数递增、周期 `DELETE` 清空重读及外部网关 `/api/scada/ingest` 回归测试。

## v0.8.0（2026-11-23）

- **用户要求原文**：
  > 1.SCADA要像真实的那样就应该随着时间推演啊，你没有做模拟，反而直接提供全部数据，我要看到每隔5秒更新SCADA数据，现在作为模拟情况，就从上午6点的数据一直播放到下午六点，循环播放吧。2.安卓端也记得同步。3.选时从区间，变成终点和回溯时长。

- **AI 具体实现**：
  - **SCADA 5 秒模拟推演时钟与回溯解析引擎（`src/frontend/incidents.py`）**：
    - 新增线程安全模拟时钟 `SimClock`：以 `2026-09-15T06:00:00` 为起点、每 5 秒真实时间推进 1 帧（5 秒 SCADA 数据），播放至 `18:00:00`（共 `8,641` 帧）后自动循环回绕至 `06:00:00`，支持 `seek()` 与 `reset()`；通过 `resolve_device_sim_now` 确保实时模式不泄露模拟当前时刻之后的未来数据。
    - 新增 `parse_flexible_end_time`（兼容 `HH:MM[:SS]` 与完整 ISO 时间）与 `resolve_end_and_lookback`（将可选终点时刻 + 回溯时长 `lookback_minutes` 解析为实测查询窗口）。
    - 更新 `list_scada_devices`、`query_device_scada_series`（返回 `sim_clock`、`is_live`、`lookback_minutes` 与末帧快照 `latest_point`）及 `scan_scada_active_alerts`（动态扫描 `[sim_now - 30m, sim_now]` 并输出当前激活告警）。
  - **后端接口改版（`src/frontend/api.py`）**：
    - 升级 `GET /api/telemetry` 与 `GET /api/scada/series` 支持 `end_time`（留空跟随 `sim_now`）与 `lookback_minutes` 参数（同时兼容既有 `?window=` 与 `(start_time, end_time)` 调用）；`GET /api/presets` 补充 `lookback_minutes`。
    - 升级 `POST /api/diagnose` 与 `POST /api/archives/{trace_id}/turns` 支持按 `end_time + lookback_minutes`（含 `lookback_minutes=0` 纯问答）提交，内部仍规范化映射为 Schema 5.0 状态上下文。
    - 新增本机受控控制台时钟接口 `GET /api/console/sim-clock` 与 `POST /api/console/sim-clock`，允许拨动模拟时钟快速检验早班平稳/轴承超温/口环过载及 `18:00→06:00` 回绕，同时在 `_collect_combined_alerts`、`/api/console/bootstrap` 与 `/api/health` 同步下发 `sim_clock`。
  - **手机 Web 与安卓端（`src/frontend/web/` & `android/`）及 PC 控制台（`src/frontend/console/`）同步**：
    - 将手机端 `诊断` 表单、`存档` 抽屉复测追问栏、手机端 `遥测` 视图及 PC 控制台 `SCADA 时序` 视图的全部 `[起点, 终点]` 区间输入替换为 `终点时刻（可选，留空跟随实时）+ 回溯时长`。
    - 手机端 `遥测` 与 PC 控制台 `SCADA 时序` 在实时模式下每 5 秒原地刷新 SVG 曲线与最新帧指标，不重排 DOM、不丢失滚动位置与指针悬停读数；PC 控制台新增模拟时钟状态栏与快跳选择器。
    - 递增版本号至 `0.8.0`（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`android/app/build.gradle.kts` `versionCode = 8`），同步重编 `android/app/build/outputs/apk/debug/app-debug.apk`，并在 `tests/test_pc_console.py` 与 `tests/test_frontend_api.py` 增补模拟时钟步进、循环回绕、未来帧隔离与回溯时长解析测试。

## v0.7.0（2026-11-23）

- **用户要求原文**：
  > 我还要一个pc的控制台，作为后端某些功能的控制器，管理与手机的链接，可以直接查看手册文档，查询某一台设备的SCADA时序图。还要显示当前存在的故障情况和预警情况。
  >
  > （交互确认）
  > 1. 独立 PC 桌面 Web 控制台（/console 专页 + scripts/pc_console.py 一键启动服务并弹出桌面窗口，本机免密直连、局域网隔离管理接口）
  > 2. 手机连接管理：查看在线手机列表（IP、设备标识、最近请求时间）、一键更换密钥、强制踢下线/注销会话、展示 APK 下载码与免输密钥配对二维码
  > 3. 我的想法是安全人员的手动报警，或者什么监管系统的报警。总而言之是真实存在的问题。加上SCADA的问题监测也是应该的。但是我们现在没有实际的场景，只能先留好接口，以及做好测试用例。

- **AI 具体实现**：
  - **新增故障/预警持久化与多设备 SCADA 监测引擎（`src/frontend/incidents.py`）**：
    - 建立独立 SQLite 存储 `IncidentStore`（`plant_incidents` 表，WAL 模式），支持安全员手动上报（`MANUAL_SAFETY`）与外部监管系统推送（`SUPERVISORY_SYSTEM`）的创建、基于 `external_ref` 的未消除态幂等更新、`OPEN` / `ACKNOWLEDGED` / `RESOLVED` 状态流转与 3 套内置测试报警模板 `SAMPLE_INCIDENT_TEMPLATES`。
    - 实现 `list_scada_devices`、`query_device_scada_series`（复用 `analyzer._segment_metrics` 与 `_judge_flags` 输出 8 通道序列与规则命中）及 `scan_scada_active_alerts`（扫描全部设备最新 30 分钟 SCADA 数据并按国标红线/预警线自动汇总当前故障与预警）。
  - **新增零依赖二维码生成与手机会话管控（`src/frontend/qr_svg.py`、`src/frontend/lan.py`）**：
    - 实现纯 Python ISO/IEC 18004 Byte 模式二维码 SVG 渲染器 `render_qr_svg`（ECC Level L，Version 1–6），固定白底黑码静区保证深色主题可扫。
    - 在 `src/frontend/lan.py` 新增 `MobileSessionTracker`、`parse_client_label` 与 `save_lan_key`，支持基于 `X-PHM-Device` 与 IP/UA 的终端追踪、单端强踢封禁与密钥持久化；同步更新 `src/frontend/web/app.js` 附带 `X-PHM-Device` 请求头。
  - **扩展控制台与监管系统接口（`src/frontend/api.py`）**：
    - `create_app` 支持绑定 `discovery_responder` 并以可变 `lan_runtime` 热更新 HTTP 与 `UDP 8766` 密钥；新增仅限回环 IP 访问的 `/console` 专页及 `/api/console/*` 控制接口（`bootstrap`、`mobile/sessions`、`kick`、`lan/rotate-key`、`alerts`、`incidents`）。
    - 预留外部监管系统标准接入接口 `GET /api/incidents`、`POST /api/incidents/ingest`、`POST /api/incidents/{incident_id}/resolve` 及多设备 SCADA 查询接口 `GET /api/scada/devices`、`GET /api/scada/series`。
  - **实现 PC 桌面控制台前端与一键启动器（`src/frontend/console/`、`scripts/pc_console.py`、`scripts/lan_server.py`）**：
    - 构建双栏 PC 控制台 `index.html`、`console.css`、`console.js`（共享 `tokens.css` 与 `themes.js` 色板），涵盖 `态势与报警`（来源/级别筛选、测试模板注入、安全员弹窗上报、一键跳查对应设备时序）、`手机连接`（双二维码展示、密钥显隐、更换密钥确认框、终端强踢与 5 秒静默轮询）、`SCADA 时序`（多设备选择、快捷时段、8 通道悬停读数图）与 `手册文档`（章节目录与全文检索）。
    - 新增 `scripts/pc_console.py` 并扩展 `scripts/lan_server.py --console` 弹出 `1360×860` 桌面控制台窗口。
  - **版本升级、全套测试与打包对齐**：
    - 新增 `tests/test_pc_console.py` 覆盖回环访问隔离、手动/监管报警幂等与消警、SCADA 自动监测合并、多设备曲线查询、手机强踢及密钥轮换同步；版本号递增至 `0.7.0`（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`、`android/app/build.gradle.kts`），同步重编调试 APK 并更新 `docs/frontend.md` 与 `.gitignore`。

## v0.6.0（2026-11-22）

- **用户要求原文**：
  > 先做出一个安卓前端，让我测试一下吧，
  >
  > （交互确认）
  > 1. 封装轻量原生壳 APK（复用现有 src/frontend/web/ + Kotlin 原生 UDP 8766 自动发现与相册/拍照桥）：完整保留四视图、逻辑链跳转与调色板，编译快且双端同源
  > 2. 产出可安装的 app-debug.apk 并启动本机 8765/8766 服务端，发到同 Wi-Fi 安卓真机（或插 USB 真机由 AI 执行 adb install）实测

- **AI 具体实现**：
  - **新建轻量级 Kotlin 原生壳工程 `android/`（包名 `com.centripump.phm`，`minSdk 26` / `targetSdk 34`）**：
    - 配置 `android/settings.gradle.kts`、`android/build.gradle.kts`（AGP `9.5.2`）、`android/gradle.properties` 与 `android/app/build.gradle.kts`；通过 Gradle `syncWebAssets` 任务在构建期自动将 `src/frontend/web/` 同步为 APK 内置 `assets/web/` 静态资源，实现桌面 Web 与安卓原生壳单源同步。
    - 新增 `LanDiscoveryClient.kt`：实现与 `src/frontend/lan.py` 严格一致的 `UDP 8766` HMAC-SHA256 广播自动发现协议（向本机活跃网卡广播地址、`255.255.255.255` 及 `10.0.2.2` 发送签名探针并常量时间校验服务端回包），并提供活跃私网 Wi-Fi 网段前缀识别 `detectLocalSubnetPrefix()`。
    - 新增 `NativeBridge.kt`：向 WebView 注入 `CentriPumpNative` 桥接对象，暴露 `isAndroidShell()`、`getDeviceSubnetPrefix()`、`discoverLanServer(secretKey)`、`copyText(text)`（剪贴板回退）与 `syncSystemBars(hexColor, isDark)`（状态栏、导航栏及图标明暗与前端 11 色语义色板实时联动）。
    - 新增 `MainActivity.kt`、清单与矢量应用图标资源：本地 `http://localhost` 虚拟源拦截加载 `assets/web/` 资产（其余局域网地址直连后端），通过 `WindowInsetsCompat` 处理系统栏与软键盘避让，通过 `FileProvider` + `ActivityResultContracts` 桥接相机拍照与相册多图上传，并注册系统返回键监听与 `centripump://pair?k=...` 深链入口。
  - **双端同源增强与局域网直装入口**：
    - 在 `src/frontend/web/themes.js` 补充 `CentriPumpNative.syncSystemBars` 联动调用；在 `src/frontend/web/app.js` 补充原生 UDP 发现优先链路、真机网段前缀优先扫描、原生剪贴板回退与 `window.__phmHandleBack` 浮层逐级收起（保留当前滚动位置与草稿）。
    - 在 `src/frontend/api.py` 扩展 CORS 规则支持 `appassets.androidplatform.net`，增加 `Access-Control-Allow-Private-Network: true` 中间件放行 Chromium Private Network Access 预检，并新增免鉴权 `GET /api/lan/apk` 端点供同局域网安卓真机直接下载安装包。
  - **版本、日志与测试**：
    - 依赖调整：`androidx.activity:activity-ktx` 采用 `1.9.3` 以对齐本机 `compileSdk 34`。
    - `.gitignore` 忽略 `android/.gradle/`、`android/build/`、`android/app/build/`、`android/local.properties` 与 `.archify/`；版本号递增至 `0.6.0`（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`），同步更新 `docs/frontend.md` 与 `tests/test_frontend_api.py`。

## v0.5.1（2026-11-21）

- **用户要求原文**：
  > maxtoken调大一点吧，上下文还是很宽敞的。
  > 完成调整后给我讲讲当前情况，流程规划。

- **AI 具体实现**：
  - 在 `src/utils/llm_client.py` 新增环境变量可调常量 `DEFAULT_MAX_TOKENS`（默认 `32768`）与 `REVIEW_MAX_TOKENS`（默认 `16384`），将主对话/诊断模型 `model` 与多模态模型 `vision_model` 的 `max_tokens` 扩容至 `32768`，将独立复审模型 `review_model` 扩容至 `16384`，并将默认请求超时 `DEEPSEEK_TIMEOUT` 由 `60` 提升至 `120` 秒。
  - 在 `src/sub_agents/manual_agent/manual_llm.py` 新增 `LLM_MAX_TOKENS`（默认读取 `LLM_MAX_TOKENS` 或 `DEEPSEEK_MAX_TOKENS`，兜底 `32768`），显式传入 `get_llm()` 的 `ChatOpenAI(..., max_tokens=LLM_MAX_TOKENS)` 并对齐 `LLM_TIMEOUT=120`，解除手册查询重写与检索审阅对 SDK 默认 4096 上限的依赖。
  - 更新 `.env.example` 补充 `DEEPSEEK_MAX_TOKENS=32768`、`DEEPSEEK_REVIEW_MAX_TOKENS=16384` 与 `DEEPSEEK_TIMEOUT=120` 配置示例；同步放宽 `configs/prompts/manual.yaml`，移除此前的硬性字数/条数压制，改为“合并重复条款，避免无实质增量的同义复述”。
  - 版本号由 `0.5.0` 递增至 `0.5.1`（`pyproject.toml`、`src/centripump_phm/__init__.py`、`README.md`）。

## v0.5.0（2026-11-21）

- **用户要求原文**：
  > 我的想法是做成逻辑链条，给ai一个工具，每次ai编写诊断时都调用这个工具，工具有参数可指向某段内容，将各条诊断和前文的某些数据和文本绑定，上下文和用户不可见，但是程序上会形成绑定，用户可以点击跳转，诊断的复查也会更加方便。工单的概念可以去掉了，做好存档就行了。我觉得不应该提供报告生成功能，因为报告也是人审查的，ai写的话人也审查不过来，最终只能ai写ai查就不好了，这个得手写。

- **AI 具体实现**：
  - **建立基于 AI 工具调用的诊断逻辑链与隐藏程序绑定机制（Schema 5.0）**：
    - 在 `src/schemas/state/session.py` 新增 `AnchorTargetKind`、`LogicNodeKind`、`LogicBinding`、`LogicNode`，扩充 `ConversationTurn`（`lead_in`、`logic_chain`）、`RepairStep`（`origin_turn_index`、`origin_node_id`）与 `RuleReviewResult`（`flagged_node_ids`）；更新 `src/schemas/state/workflow.py`（`schema_version = "5.0"`）与 `__init__.py`（确保全部枚举与模型进入 Checkpoint `JsonPlusSerializer` 白名单）。
    - 新增 `src/orchestrator/logic_chain.py`：构建覆盖本轮现场输入与观测别名（`turn:{t}:engineer` / `obs:*`）、历史问答（`turn:{k}:engineer` / `assistant`）、SCADA 全窗与分段指标（`metric:*`）、时序状态分段（`segment:*`）、国标阈值规则码（`flag:*`）、ISA-5.1 报警码（`alarm:*`）、视觉缺陷发现（`vision:*`）、手册规程引文（`manual:*`）与维修步骤（`step:*`）的统一可寻址目录 `build_upstream_catalog`。
    - 在 `src/utils/execution_store.py` 新增 `invoke_tool_loop_recorded`、在 `src/utils/llm_client.py` 新增 `invoke_tool_loop`，并更新 `configs/prompts/assistant_turn.yaml`：强制主推理 AI 每次编写诊断都经真实 `bind_tools` 调用 `EmitLogicNodeTool`（通过 `parent_ids` 串联 `OBSERVATION → INFERENCE → ACTION` 逻辑链，通过 `bindings` 指向 `source_id` 与精确 `quote_span`）与 `FinalizeDiagnosisTurnTool` 收尾。
    - **上下文与用户双不可见、程序强绑定**：`materialize_logic_turn` 校验 `bindings` 合法性与子串字符偏移 `char_start`/`char_end`、清理前向/自指 `parent_ids` 与虚构锚点，并通过 `sanitize_visible_text` 剥离任何可能泄漏的内部编号或 `source_id`；`assistant_reply_node` 送入后续多轮对话的 `prior_turns` 仅包含纯净文本，确保后续大模型上下文与终端用户视野均不被绑定元数据污染。
    - **复审增强**：`rule_reviewer_node`（及 `configs/prompts/rule_reviewer.yaml`）接收每条 `LogicNode` 及其绑定上游数据的地面真值对照表 `logic_chain_audit`，同步核查硬性安全底线与绑定一致性，并将存在冲突或失实的节点写入 `flagged_node_ids`（前端标注 `复审存疑`）。
  - **彻底移除报告生成与“工单”概念，收敛为纯粹的会话结构化存档**：
    - 删除 `src/schemas/report.py`（`write_diagnosis_report`）、`src/schemas/state/delivery.py`（`DeliveryState`）以及历史生成的 `docs/cases/*_report.md`、`docs/cases/*_report.json` 与 `docs/state_flow_report.*`；新增 `src/schemas/state/archive.py`（`ArchiveState`），在 `src/schemas/state/diagnosis.py` 与 `data/sample_inputs/cases/case_*.json` 用 `archive` 替代 `delivery`。
    - 将主图末节点由 `reporter` 替换为 `archiver`（`src/orchestrator/nodes.py`、`graph.py`、`validation.py`），仅汇总 `traceability` 并计算 `archive_sha256`；在 `src/orchestrator/runner.py` 新增纯 JSON 落盘入口 `write_state_archive`，移除全部 Markdown 报告生成参数；同步更新 `main.py`（`--archive-out`）、`scripts/run_demo.py` 与 `scripts/run_typical_cases.py`。
    - 删除 `SessionStatus`（`OPEN`/`RESOLVED`）与 `SessionState.status`；在 `src/frontend/api.py` 移除 `/api/cases*` 与 `/status` 结案切换接口，统一替换为 `/api/archives`、`/api/archives/{trace_id}`、`/api/archives/{trace_id}/steps` 与 `/api/archives/{trace_id}/turns`。
  - **重构前端可点击跳转逻辑链交互与全套测试隔离**：
    - 重构 `src/frontend/web/index.html`、`styles.css` 与 `app.js`：导航 tab 改为 `存档`（移除 `排查中`/`已结案`/`标记结案` 与 `导出报告` 按钮）；存档抽屉将每轮诊断展示为可点击逻辑链，点击任一节点即联动高亮上下游节点、自动展开《存档底账与原始依据》`<details>`、按 `scroll-completion-effects` 规范平滑滚动居中目标元素、用 `<mark class="bound-span">` 标出绑定的精确文本片段，并支持同一节点多依据轮换跳转、引文直达手册章节及 `#jump-live-status` 无障碍语音播报。
    - **工具调用稳定化与输出上限扩容**：在 `invoke_tool_loop_recorded` 中补齐对 `AIMessage.invalid_tool_calls` 与原始 `additional_kwargs["tool_calls"]` 的 `ToolMessage` 配对回填，并在 `calls_to_logic_draft` 增加单条损坏节点的局部容错；在 `src/utils/llm_client.py` 将 `model` / `vision_model` `max_tokens` 提升至 `8192`（`review_model` 提升至 `4096`），在 `configs/prompts/manual.yaml` 收敛提炼条目为 3～6 条以消除长度截断。
    - 新增 `tests/conftest.py`（自动重定向测试期 `PHM_CHECKPOINT_DB` 避免污染 `data/checkpoints.db`）、`tests/test_logic_chain_and_archive.py`，同步重构全部测试契约、版本递增至 `0.5.0`、刷新全仓文档与 `docs/diagnosis_graph.png`；实测全量 `pytest` 全部通过，6 个典型案例（含多模态视觉、8～14 个逻辑链节点与 18～37 处绑定）零降级 `PASS`，多模态演示 `run_demo.py` 八项全过。

## v0.4.0（2026-11-21）

- **用户要求原文**：
  > 1.我希望进一步改进这个系统使之可以循环工作，比如工程师可以一步步的维修，再进行问答，可以一步步的从智能助理得到回复。2.当前安全门禁到底检查了些什么东西，拦住了哪些东西，真的有效吗。
  >
  > 我感觉安全门禁好像有点形象工程，没什么实际用处啊，反而会破坏ai的回复。
  >
  > （交互确认）
  > 1. 安全门禁清除方案：彻底移除门禁管理，我要做成一个多轮对话的智能助理，安全门禁则改为提醒机制，过于危险的情况会直接弹出红色通知，告知工程师要做好安全措施，以及应该如何处理和诊断，智能助理的意见应该仅供参考，并通过一些硬性的要求和状况做成弹窗提醒工程师，如果和智能体的意见冲突了那应该以硬性的要求为主，最终智能助理回复工程师前还可以用其他ai根据规则进行复审。而不是用门禁拦截智能体的回复，这不会产生什么作用，而且智能体本身就不能作为权威信源，就算加上审查也不应该。
  > 2. 分步维修与循环问答方式：(Recommended) 同工单连续排障会话（点开工单即可多轮文字问答、勾选维修步骤，也可中途补传新照片或新时间窗触发增量分析）

- **AI 具体实现**：
  - **彻底移除后置安全门禁，升级状态契约为 Schema 4.0（`AlertState` + `SessionState`）**：
    - 删除 `rules/safety_guard.py`、`rules/ram_matrix.json`、`src/schemas/state/safety.py`、`src/schemas/state/human.py`、`docs/safety_guard.md` 与 `tests/test_safety_guard.py`。
    - 在 `src/schemas/state/common.py` 中移除 `RiskLevel`、`SafetyDecision`、`ReviewDecision`，新增 `AlertSeverity`（`NONE` / `NOTICE` / `DANGER`）；新增 `src/schemas/state/alert.py`（`AlertState` 与 `DEFAULT_REFERENCE_DISCLAIMER`）和 `src/schemas/state/session.py`（`SessionState`、`RepairStep`、`ConversationTurn`、`RuleReviewResult`）。
    - 更新 `src/schemas/state/workflow.py` 为 `"4.0"`，`delivery.py` 移除虚拟派单 `report_uri` 与 `dispatch_type`，更新 `diagnosis.py`、`__init__.py`、`validation.py` 与 `src/schemas/report.py`。
  - **新建确定性硬性安全提醒引擎，并修复既往阈值检测盲区**：
    - 在 `rules/thresholds.py` 新增 `BEARING_TEMP_NDE_TRIP` 与 `BEARING_TEMP_NDE_WARN` 规则目录，在 `src/sub_agents/data_agent/analyzer.py` 补全非驱动端轴承最高温度 `max_temp_nde` 判定。
    - 新建 `rules/safety_notice.py`（零大模型调用）：针对驱动端/非驱动端高温、超振、吸上低压、过载伴活跃分段低流量（解决全窗口均值掩盖短时卡阻盲区）、视觉任意 `SEVERE` 严重缺陷及现场高危词（冒烟、起火、喷溅、抱死、断裂等），生成 `severity="DANGER"` 与 `popup_required=True`；给出具体的安全措施（LOTO、自然冷却至 50℃ 以下、闭阀泄压至 0 MPa 等）和诊断指引，始终附带“智能助理意见仅供参考、冲突时以硬性要求为准”的声明，绝不删改或阻塞智能体答复。
  - **接入同工单多轮连续排障编排与回复前独立 AI 规则复审**：
    - 在 `src/utils/llm_client.py` 新增独立复审模型单例 `review_model` 与 `invoke_review_structured`；新建 `configs/prompts/assistant_turn.yaml` 与 `configs/prompts/rule_reviewer.yaml`，更新 `configs/prompts/manual.yaml`。
    - 将 `src/orchestrator/graph.py` 与 `nodes.py` 演进为十一节点拓扑：`safety_notice → assistant_reply → rule_reviewer → reporter`；放开 `start_node` 与 `data_node` 支持双端空时间窗纯文字问答，`vision_node` 与 `manual_node` 支持跨轮增量去重合并，`rule_reviewer_node` 检出 AI 回复与硬性规程冲突时不掩盖正文，而是通过 `merge_review_conflict_into_alert` 升级为 `DANGER` 红色弹窗提醒；在 `runner.py` 新增 `sync_repair_steps` 与 `run_followup`。
  - **重构局域网后端 API 与移动优先前端连续排障界面**：
    - 在 `src/frontend/api.py` 重构 `_summarize_state`，新增 `POST /api/cases/{trace_id}/steps`、`POST /api/cases/{trace_id}/turns` 与 `POST /api/cases/{trace_id}/status`。
    - 按 `front_design` 与 `modern-web-guidance`（`dialog`、`accessibility`）重构 `src/frontend/web/`：筛选器改为提醒与结案状态筛选，工单详情抽屉支持多轮问答流、可勾选 `repair_steps` 清单、追问草稿局部保留与补传照片/复测窗口；新增原生模态红色高危弹窗 `#danger-alert-dialog`；`pyproject.toml` 与 `src/centripump_phm/__init__.py` 递增至 `0.4.0`。
  - **测试矩阵重建、案例重跑与文档对齐**：
    - 更新 `scripts/run_demo.py`、`scripts/run_typical_cases.py` 与 `tests/` 下全部契约测试，新增 `tests/test_safety_notice_and_loop.py`（覆盖 NDE 超温、活跃分段低流量过载、非泄漏类视觉严重缺陷、文本高危词、AI 规则复审冲突弹窗升级、无窗口纯问答与同工单多轮循环恢复）；全量测试 `59 passed`，6 个典型案例（含多模态视觉）及多模态全链路演示均实测通过，同步刷新 `docs/diagnosis_graph.png`、`docs/cases/`、`docs/state_flow_report.*` 与全仓文档。

## v0.3.0（2026-11-20）

- **用户要求原文**：
  > 1.不需要离线模式，这个系统就是单纯的智能助理。2.前端也没必要这么多种链接方式，留下局域网就行了，3.链接方式能不能自动化一点，我觉得有密钥确保隐秘性和局域网链接就可以了，当前前端还需要手动填入网址和端口，每次还都不同，处理起来很麻烦。4.做好更新日志和版本号管理，更新日志要原文记录我的要求，完整的记录ai的具体实现。写进文档里，每次都要做。
  >
  > ->完成更新和commit再向我汇报。

- **AI 具体实现**：
  - **全面移除离线模式，收敛为纯在线大模型智能助理（Schema 3.0）**：
    - 删除 `ContextState`、`DataRequest`、`ManualRequest` 与 `create_initial_state` 中的 `analysis_mode`、`manual_backend`、`manual_uri`、`use_rewrite`、`use_review` 等离线/双轨切换字段；将 `WorkflowState.schema_version` 升级至 `"3.0"`，删除 `DataState.semantic_status` 与 `ManualState.generation_status` 中的 `"OFFLINE"` 枚举，删除 `ManualState.backend` 与 `ReasoningState.method`。
    - 重构 `src/orchestrator/nodes.py`：移除 `engineer_text_node` 原文直存离线分支、`vision_node` 离线拒执行分支以及 160 余行 `_rule_reasoner_node` 离线规则归因代码；凡存在有效输入线索均统一经过 DeepSeek 大模型执行现象提炼、多模态识图、向量检索合成与白名单归因，仍由确定性 `SafetyGuard` 执行最终红线门禁。
    - 重构 `src/sub_agents/data_agent/data_nodes.py` 与 `src/sub_agents/manual_agent/`：删除离线模板描述与 `retrieve_local_manual` 本地关键词匹配，检索子图固定启用查询重写、余弦拒答、CrossEncoder 重排、充分性审阅与大模型规程提炼。
    - 清理 `src/schemas/report.py`、`scripts/build_knowledge_base.py`、`scripts/run_demo.py`、`scripts/run_typical_cases.py`、`scripts/run_vision_samples.py` 中的 `--offline` / `--online` / `--rag` 双轨参数，迁移全部输入案例 JSON 并通过真实 DeepSeek 模型与多模态视觉重跑更新 `docs/cases/*_report.md` 及 `.json`。
  - **收敛前端为唯一局域网通道，实现密钥鉴权与免输网址/端口自动连接**：
    - 新增 `src/frontend/lan.py`：自动解析本机真实 RFC 1918 物理局域网 IPv4 地址（自动过滤代理 TUN、WSL、Docker 等虚拟网卡）；支持从 `.env` 读取或首次自动生成持久化至 `data/.lan_key`（已加入 `.gitignore`）的高强度访问密钥 `PHM_LAN_KEY`；固定 HTTP 服务端口 `8765` 与 UDP 自动发现端口 `8766`，彻底消除随机跳端口；实现基于 `PHM_LAN_KEY` 的 HMAC-SHA256 UDP 广播发现应答器（未持正确密钥的探测包静默丢弃，不暴露端口）。
    - 重构 `src/frontend/api.py`：限定局域网私有网段 CORS；所有业务接口（`/api/health`、`/api/presets`、`/api/cases`、`/api/diagnose`、`/api/telemetry`、`/api/manual*`）强制校验 `X-PHM-Key` / `Bearer` 头或 HMAC 签名的 `HttpOnly` 会话 Cookie `phm_lan_session`；新增无敏感信息的同网段节点探针 `GET /api/lan/ping` 与密钥登录接口 `POST /api/lan/auth`。
    - 重构 `src/frontend/web/index.html` 与 `src/frontend/web/app.js`：移除“离线/在线推理通道”切换器，常驻启用现场照片上传；全界面**零网址输入框、零端口输入框**；支持 `#k=<密钥>` 免输配对链接自动写入本地凭据并即时抹除地址栏哈希，独立壳环境下自动扫描局域网 `8765` 节点，首次未配对设备仅弹出单一“访问密钥”密码框；设置抽屉新增版本号展示、“复制配对链接”与“更换密钥”。
    - 删除旧 `scripts/preview_android.py`，新增唯一局域网启动器 `scripts/lan_server.py`（默认监听 `0.0.0.0:8765` 与 UDP `8766`，输出局域网地址、访问密钥与免输配对链接，可选 `--window` 打开本机 412×915 局域网窗口）。
  - **建立版本号与更新日志规范**：
    - `pyproject.toml` 与 `src/centripump_phm/__init__.py` 统一维护 `__version__ = "0.3.0"` 并透传至后端 API 与前端设置面板；新增 `docs/changelog.md`，同步修订全仓文档与 `meta-skill` 持久规则。
    - 更新 `tests/` 下全部测试套件并新增局域网密钥鉴权、未授权 `401` 拦截、UDP HMAC 自动发现及无离线/无端口输入框断言测试（全量 `65 passed`）。

## v0.2.0（2026-11-18 · Commit `3a74133`）

- **用户要求原文**：
  > 1. 清除掉原有的安卓前端，这个前端版本我不满意
  > 2. 创建或者寻找数据集，完成几个典型的测试案例和一份一整天的SCADA数据集，以及一份不下于5万字的工业离心泵原理和维修指南，保证一个没有相关背景的工作者可以快速的判断和上手维修。
  > 3. 我不知道怎么给你注入skill，你可以自己看，`front_design`，这是我自制的前端设计指南。首先将所有文档中的文本和代码视作给程序员的前端，按照这个规范逐条审视并重构文档系统，清除过时文档和废弃条款，重写各个文档和代码文件。然后按照这个设计规范，完成安卓前端的设计，先不要编译，直接本地开个窗口给我测试。
  >
  > ->确认完成所有任务并打开窗口后再向我汇报。

- **AI 具体实现**：
  - 彻底清除旧版 `android/` 原生壳与关联旧接口文件，回退至干净后端基线并保留本地工具链缓存。
  - 扩展 `scripts/scada_generator.py` 增加 `full_day` 24 小时连续班次场景，生成 17,280 条 5 秒等间隔数据（`data/sample_inputs/full_day_2026-09-15_scada.csv` 并写入 `data/scada.db`），构建覆盖 `PASS` / `MANUAL_REVIEW` / `BLOCK` / `INSUFFICIENT_DATA` 的 6 个典型故障测试案例（`data/sample_inputs/cases/case_01..06.json`）。
  - 编写十篇制《工业离心泵原理、故障快速判断与标准化维修指南》（`data/manuals/industrial_centrifugal_pump_guide.md`，纯中文汉字 70,672 字），切片 489 块（连同演示手册共 493 块）构建 Chroma 向量库。
  - 按 `front_design` 规范删除 10 份历史重复阶段报告及死置配置文件，重命名 `router.yaml` 为 `engineer_text.yaml`，重写全仓 Markdown 文档（单一表达、唯一增量、`<= 2` 层标题）与报告导出器（空表自动隐藏）。
  - 实现移动优先四视图现场前端（工单、诊断、遥测、指南）与单 SVG 三扇区成对调色板选择器，完成 67 项自动化测试验收。

## v0.1.0（2026-11-17 · Commit `cef5544`）

- **基线实现**：完成九节点 LangGraph 主诊断图、Data / Manual 子图私有状态隔离与 Checkpoint 恢复、Chroma + CrossEncoder 检索重排接入、确定性 `SafetyGuard` 风险矩阵裁决及 SQLite 原始证据归档。
