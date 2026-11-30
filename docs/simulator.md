# 平行外部现场模拟器使用指南（无头版）

`scripts/dev_workbench.py` 是完全独立于生产后端的无头（Headless）外部现场仿真服务，不设网页前端，也不导入任何 `src/frontend/*` 模块或直接读写生产库（`scada.db` / `ops.db` / `incidents.db`）。

## 1. 启动与双域隔离机制

```powershell
# 默认绑定 127.0.0.1:8769，按 1 秒/帧实时演化 2 台虚拟离心泵
.venv/Scripts/python.exe scripts/dev_workbench.py
```

- 模拟器自己维护独立历史数据库 `data/sim_plant_historian.db`（表 `scada_telemetry`），首次冷启动自动生成 `PUMP-IS100-80-160-01`（1# 主输送离心泵）与 `PUMP-IS100-80-160-02`（2# 备用加氢泵）12 小时平稳基线数据。
- **如何在控制台使用测试工具**：打开控制台 `设置 → 数据接入`，切换为 **测试工具** 并点击 **自动发现并接入测试工具**（默认扫描 `127.0.0.1:8768–8778`）。切换后，控制台右下角显现可拖动的圆形 **线画工具箱按钮**（默认收起，带状态指示点），点击展开一层控制面板即可面向当前监测设备一键切换带真实前导历史的场景演进预设（轴承干磨演进 / 吸入汽蚀演进 / 口环过载演进 / 机封渗漏演进 / 恢复当前正常，按实时时钟自动经历预警、恶化峰值并自动恢复消警留史）、触发/消除外部 SIS/DCS/HSE 预设报警或重置现场；真实模式下该按钮严格隐藏，且与真实接口数据完全隔离、互不污染。

## 2. 命令行与 REST 控制接口

所有控制操作直接向 `http://127.0.0.1:8769/api/sim/action` 发送 JSON 请求即可。

| 操作 | 方法与路径 | 说明 |
| :--- | :--- | :--- |
| 服务探活 | `GET /api/sim/ping` | 控制台自动发现入口，返回虚拟泵列表与状态 |
| 查询完整状态 | `GET /api/sim/state` | 返回当前模拟时钟、总帧数及各泵传感器读数 |
| 查询设备 / 曲线 / 指标 | `GET /api/sim/devices` · `/api/sim/series` · `/api/sim/channel-metrics` | 模拟外部数据域数据源 |
| 增量拉取 / SSE 实时流 | `GET /api/sim/delta` · `GET /api/sim/stream` | 按游标增量推送每秒最新单帧，绝不重传历史全量 |
| 控制模拟演进 | `POST /api/sim/action` | 通过 `action` 字段注入工况变化或调节速率 |

### PowerShell 常用控制命令

```powershell
# 1. 对 1# 泵注入「轴承干磨」故障（几秒后控制台「工单」会自动弹出严重报警）
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8769/api/sim/action -ContentType "application/json" `
  -Body '{"action":"set_pump_fault","device_id":"PUMP-IS100-80-160-01","fault_mode":"BEARING_DRY","emit_immediately":true}'

# 2. 恢复 1# 泵为「正常稳态」（温度振动降回正常后，控制台自动报警会自动消除）
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8769/api/sim/action -ContentType "application/json" `
  -Body '{"action":"set_pump_fault","device_id":"PUMP-IS100-80-160-01","fault_mode":"NORMAL","emit_immediately":true}'

# 其他可选 fault_mode：CAVITATION（吸入汽蚀）、OVERLOAD（口环过载）、SEAL_LEAK（机封微渗）、STOPPED（切泵停机）

# 3. 调节演进速度（0 暂停，1 正常 1s/帧，5 或 30 加速）或手动推进 N 帧
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8769/api/sim/action -ContentType "application/json" `
  -Body '{"action":"set_speed","speed_multiplier":5}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8769/api/sim/action -ContentType "application/json" `
  -Body '{"action":"step_frames","frames":60}'

# 4. 模拟外部 SIS 监管联锁报警（模板可选 tpl_sis_seal_leak / tpl_dcs_suction_dp / tpl_hse_bearing_hot）
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8769/api/sim/action -ContentType "application/json" `
  -Body '{"action":"send_sis_alarm","template_id":"tpl_sis_seal_leak","device_id":"PUMP-IS100-80-160-02"}'

# 5. 重置模拟器自身 12h 历史库（绝不会影响真实生产数据库）
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8769/api/sim/action -ContentType "application/json" `
  -Body '{"action":"reset_plant","seed_hours":12}'
```

## 3. 用模拟器历史库测试「真实数据库拉取」

如需测试控制台在 **真实数据接口** 模式下如何配置外部 SQLite 数据库拉取：在控制台 `设置 → 数据接入 → 真实数据接口 → 外部时序数据库对接` 中填入 `data/sim_plant_historian.db`（表 `scada_telemetry`），即可演练连接测试、设备发现与自动增量同步流程。
