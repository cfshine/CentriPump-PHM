# 局域网现场前端与自动连接规范

本文档定义 `src/frontend/` 与 `scripts/lan_server.py` 的唯一局域网通信机制、密钥鉴权模型、可点击跳转诊断逻辑链交互界面及红警弹窗规范。

## 1. 唯一局域网通道与免配置自动连接

系统仅保留**局域网 + 访问密钥**单一连接方式，前端全界面不设任何网址或端口输入框：

- **固定通信配置与真实私网识别**：`scripts/lan_server.py` 固定绑定 HTTP `8765` 与 UDP `8766` 自动发现通道（可通过 `.env` 修改）；`detect_lan_ip()` 自动提取本机物理网卡 RFC 1918 私网地址并过滤虚拟网卡。
- **持久化密钥保护（`PHM_LAN_KEY`）**：优先读取 `.env` 中的 `PHM_LAN_KEY`，未配置时首次启动自动生成 24 位密钥持久化至 `data/.lan_key`。所有业务 API（`/api/archives*`、`/api/diagnose`、`/api/telemetry`、`/api/manual*`）均强制校验 `X-PHM-Key` 头或签名 Cookie `phm_lan_session`。
- **免输配对链接**：访问 `http://<局域网IP>:8765/#k=<密钥>` 即自动保存凭据并清除地址栏哈希。
- **轻量原生安卓壳与带版本防缓存下载二维码（`android/`）**：Gradle 构建时自动同步 `src/frontend/web/` 至 APK 资产，原生层通过 `CentriPumpNative` 注入 `UDP 8766` HMAC 自动发现（`LanDiscoveryClient.kt`）、真机 Wi-Fi 网段前缀识别、系统栏明暗联动、相机拍照/端内扫码动态授权与相册多选文件桥（`FileProvider`）以及系统返回键浮层收起；局域网服务端 `_read_built_apk_meta()` 自动读取 `app-debug.apk` 与 `output-metadata.json` 构造带版本戳的下载链接 `GET /api/lan/apk?v=<ver>&b=<code>&t=<mtime>` 生成二维码，响应头强制设置 `Cache-Control: no-store`，且在 `CORSMiddleware` 与 HTTP 中间件放行 Chromium Private Network Access 预检。每次发版更新前端或移动壳后**必须重新执行 `android\gradlew.bat -p android assembleDebug` 刷新 APK 与下载二维码**。

## 2. 手机端三视图与 DeepSeek 移动版风格智能助理

手机现场端（`src/frontend/web/`，同步打包进 `android/`）全部通过 PC 端 `lan_server.py` 鉴权代理读取设备数据、报警工单与智能诊断：

| 主视图 / 抽屉 | 高频直出（0 层） | 次级收纳（1 层） | 末级下钻（2 层封顶） |
| :--- | :--- | :--- | :--- |
| **助理** (`assistant`) | 简洁对话流、输入卡内紧凑胶囊选择 `设备` 与 `时序`（无设备时自动隐藏，选定设备后直出 `5分钟以内`/`15分钟以内`/`30分钟以内`/`2小时以内`）、图片缩略图即时预览与 `.txt/.csv/.log/.json/.md` 文件上传、IME 安全发送、实时阶段进度与流式输出（`<progress class="loading-spinner">` + 逐字流式呈现）、左侧滑出历史交互记录抽屉（`<dialog class="Drawer">`）、端内多码框选/点选 `扫码` 配对 | 红色高危提醒弹窗 `<dialog>`、填写维修工单弹窗 `<dialog>`、`扫码` 中心取景框与多码点选/相册识别弹窗 `<dialog>`、上传图片大图预览弹窗 `<dialog>` | 回复卡片内可折叠《过程》（各节点耗时与结论摘要）、《推理链》与可勾选《排查清单》（`POST /api/archives/{trace_id}/steps`） |
| **工单** (`tickets`) | 经 `/api/alerts` 实时同步 PC 端当前数据源（真实/模拟器）工单列表、`含已消除` 选中态高亮、`人工上报`、一键 `待维修`/`解除屏蔽`、工单号清除、`问助理` | 人工安全上报弹窗 `<dialog>` | 无 |
| **设备** (`devices`) | 协议化设备切换、通道分组筛选、`/api/scada/stream` 1s SSE 实时演化画布（单指平移/拖演化轴、双指捏合伸缩缩放、`[earliestMs, latestMs]` 严格限域不拖出数据外、长按 ~450ms 弹出不透明右键菜单进行全局同步与归位） | 点击卡片或长按「查看指标」弹出纯数值黄/红分级通道指标弹窗 `<dialog>`、填写现场工单弹窗 | 无 |
| **设置与指南**（顶栏入口） | 外观模式（浅色/深色/跟随系统）、PC 端连接状态与数据源展示、配对链接复制与更换密钥 | `打开离心泵维修规程` 弹窗（10 篇胶囊 + 全文检索直跳） | 无 |

| 作用域 | 存储位置 | 包含状态 | 边界约束 |
| :--- | :--- | :--- | :--- |
| **全局持久** | `localStorage["phm.theme.v1"]`、`localStorage["phm.lan.v1"]`、`localStorage["phm.device.v1"]` | `mode`（浅色/深色/跟随系统）、`key`、`lastOrigin`、终端标识 | 工业级克制石板灰蓝配色（无调色板）；跨重启保持局域网重连 |
| **应用局部** | `appState`（内存） | `currentTraceId`、`historyFilter`、`includeResolved`、`woDrafts`、`pendingImages`、`pendingFiles` | 轮询刷新时保留未提交工单号/附件/聊天草稿；高危提醒每轮弹窗一次 |

## 3. 连续排障、代理工单与实时演化后端接口

- `GET /api/archives` / `GET /api/archives/{trace_id}` / `GET /api/archives/{trace_id}/stream` / `GET /api/archives/{trace_id}/images/{image_id}`：列出与读取会话完整 JSON 状态存档、通过 SSE 实时推送各中间执行阶段与流式答复增量（`event: stage / delta / done`），并鉴权安全回传现场上传图片。
- `POST /api/diagnose` / `POST /api/archives/{trace_id}/turns` / `POST /api/archives/{trace_id}/steps`：发起新对话（支持 `attachments` 文本/CSV/日志上传及不绑设备 `GENERAL-QA`）、多轮追问与维修步骤勾选持久化。
- `GET /api/alerts` / `POST /api/incidents` / `POST /api/incidents/{incident_id}/status` / `GET /api/scada/stream`：供手机端经 LAN 鉴权实时代理读取 PC 端工单报警、切换待维修屏蔽、人工上报/清除与订阅 1s SSE 通道帧。

## 4. PC 桌面控制台、外部网关/数据库连接器与平行外部现场模拟器

- **本机受控控制台（`/console`）**：仅放行 `127.0.0.1` / `::1` 回环请求（局域网访问直接返回 `403`），顶栏提供 `工单` / `设备` 两个核心主界面、`设置` 入口及 `深色/浅色` 切换（无装饰性调色板）；通道筛选、测点图表、指标算法与工单表头均通过 `channels` / `schema` 协议动态驱动：
  - **工单**：按后端 `schema.columns` 动态装配表格（无报警时按协议文案提示“当前无报警工单”）；支持按每条工单 `available_actions` 显示 `待维修` 屏蔽（`MAINTENANCE_HOLD`）及输入工单号直接 `清除`；系统自动 SCADA 报警在实时测点恢复稳态后自动消除。
  - **设备**：按 `default_window_minutes` 默认跨度首次拉取历史，随后经 `/api/console/scada/stream` SSE 每秒仅增推 1 帧实现「进一点、退一点」；滚轮缩放保持实时演进状态，按 `liveLagMs` 维持演化轴屏幕位置固定且继续以 1 秒/帧演进；拖动演化轴与视窗同步将演化轴严格限域在 `[earliestMs, latestMs]` 数据范围内；左键单击弹出非模态浮窗，按接口声明的 `metrics_spec` 呈现纯「名称 + 数值」并用黄/红视觉标记危险程度；右键一键同步全部数据图范围与演化轴（非破坏性合并历史点并保持实时演进连续不断流）；后台启动守护线程在非测试模式下自动完成大模型与 CUDA RAG 检索模型预热，确保在线诊断端到端耗时稳定压缩在 20 秒以内。
  - **设置**：分设三块：1）**数据接入**（同卡细线收拢 `真实数据接口`/`测试工具` 切换与 `default_window_minutes` 默认显示范围配置；切入测试模式时右下角显现可拖动 `48px` 圆形线画工具箱按钮 `#simw-fab`，直接面向当前选定设备一键应用带前导历史的真实演进场景或外部系统报警预设）；2）**手机终端连接**（配对/APK 二维码，支持终端单行下线/删除 `DELETE /api/console/mobile/sessions/{session_id}` 与一键 `清理` 失效或本机环回测试会话 `POST /api/console/mobile/sessions/prune`）；3）**智能助理后台**（包含后台状态指标、**多厂商模型接口配置**——按 DeepSeek / OpenAI / 通义千问 / 智谱 GLM / Moonshot / 火山方舟 / 硅基流动 / Gemini / OpenRouter / 自定义兼容分厂商独立保存 `Base URL`、`API Key`、推理与视觉模型名，支持一键保存启用热重载、连通测试 `POST /api/console/settings/llm/test` 与密钥清除，所有密钥持久化至未入库的 `data/.llm_providers.json` 且接口与审计日志严格脱敏——以及交互存档列表）。
- **外部接入最小契约**：
  - **主动拉取（外部设备数据库与 HTTP 接口）**：支持 SQLite 本地路径或 SQLAlchemy URL（PostgreSQL / MySQL / SQLite），源表最少仅需 `timestamp` + 8 路浮点传感器列（`flow_rate, press_out, press_in, temp_de, temp_nde, vib_rms_de, vib_rms_nde, motor_current`）；HTTP 拉取支持 JSON 数组或 `{"frames": [...]}`。
  - **被动推送（网关与监管 HTTP 接口，持 `X-PHM-Key` / `Bearer` 访问）**：`POST /api/scada/ingest`、`POST /api/incidents/ingest`、`POST /api/incidents/{incident_id}/resolve`。
- **无头平行外部现场接口模拟器（`scripts/dev_workbench.py`，默认 `127.0.0.1:8769`，无网页前端）**：与生产端零导入、零共享库完全隔离，自身维护独立模拟历史库 `data/sim_plant_historian.db`（预生 12 小时稳态基线），以 1 秒/帧演进并提供 `/api/sim/ping`、`/api/sim/devices`、`/api/sim/series` 与 `/api/sim/channel-metrics`；控制台切换为「测试工具」时全链路只读模拟域，与「真实数据接口」彻底隔离，详细命令与联调指南见 [docs/simulator.md](simulator.md)。

```powershell
.venv/Scripts/python.exe scripts/lan_server.py
.venv/Scripts/python.exe scripts/lan_server.py --window
.venv/Scripts/python.exe scripts/pc_console.py

# 启动无头平行外部现场模拟器（无网页 UI，1 秒/帧演进）
.venv/Scripts/python.exe scripts/dev_workbench.py

# 编译调试版安卓 APK（Gradle 自动打包 src/frontend/web/）
android\gradlew.bat -p android assembleDebug
```
