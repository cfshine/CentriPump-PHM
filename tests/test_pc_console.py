"""生产级 PC 控制台、权限隔离、审计日志、台账鲜活度、CSV 导出与持久化会话测试。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from src.centripump_phm import __version__
from src.frontend.api import create_app
from src.frontend.lan import (
    LanDiscoveryResponder,
    build_discovery_probe,
    handle_discovery_packet,
    verify_discovery_reply,
)
from src.frontend.telemetry_store import count_live_telemetry
from src.schemas.state import ArchiveState, create_initial_state

TEST_LAN_KEY = "pc-console-secret-2026"


@pytest.fixture()
def console_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PHM_CHECKPOINT_DB", str(tmp_path / "console_ckpt.db"))
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "archives").mkdir(parents=True, exist_ok=True)
    responder = LanDiscoveryResponder(
        secret_key=TEST_LAN_KEY,
        lan_port=8765,
        discovery_port=0,
        version=__version__,
        bind_host="127.0.0.1",
    )
    app = create_app(
        runtime_dir=runtime_dir,
        lan_key=TEST_LAN_KEY,
        lan_port=8765,
        discovery_responder=responder,
    )
    with TestClient(app, client=("127.0.0.1", 50123)) as local_client:
        yield local_client, app, responder, runtime_dir


def test_production_boundaries_zero_dev_coupling_and_never_wipes_on_boot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    frontend_dir = Path("src/frontend")
    for py_file in frontend_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert "src.devtools" not in content, f"{py_file} 不得依赖 src.devtools"
        assert "scada_collector" not in content, f"{py_file} 不得残留 scada_collector"

    monkeypatch.setenv("PHM_CHECKPOINT_DB", str(tmp_path / "boot_ckpt.db"))
    runtime_dir = tmp_path / "runtime_boot"
    (runtime_dir / "archives").mkdir(parents=True, exist_ok=True)

    app1 = create_app(runtime_dir=runtime_dir, lan_key=TEST_LAN_KEY)
    with TestClient(app1, client=("127.0.0.1", 50120)) as c1:
        # 空库启动保持 0 帧，绝不自动写入任何假数据
        assert count_live_telemetry() == 0
        assert c1.get("/api/console/devtools").status_code == 404
        assert c1.get("/api/console/collector").status_code == 404
        assert c1.get("/api/presets", headers={"X-PHM-Key": TEST_LAN_KEY}).status_code == 404

        ing = c1.post(
            "/api/scada/ingest",
            headers={"X-PHM-Key": TEST_LAN_KEY},
            json={
                "frames": [
                    {
                        "device_id": "PUMP-PROD-01",
                        "timestamp": "2026-11-24T10:00:00",
                        "flow_rate": 100.0,
                        "press_out": 0.31,
                        "press_in": 0.02,
                        "temp_de": 45.0,
                        "temp_nde": 43.0,
                        "vib_rms_de": 1.4,
                        "vib_rms_nde": 1.2,
                        "motor_current": 22.5,
                    }
                ]
            },
        )
        assert ing.status_code == 200
        assert count_live_telemetry("PUMP-PROD-01") == 1

    # 重启第二个生产实例：绝不清空既有实库数据
    app2 = create_app(runtime_dir=runtime_dir, lan_key=TEST_LAN_KEY)
    with TestClient(app2, client=("127.0.0.1", 50121)) as c2:
        assert count_live_telemetry("PUMP-PROD-01") == 1


def test_console_requires_loopback_and_delivers_production_bootstrap(console_env) -> None:
    local_client, app, _, _ = console_env

    for path in ("/console", "/console/", "/console/console.css", "/console/console.js"):
        res = local_client.get(path)
        assert res.status_code == 200, f"GET {path} failed: {res.status_code}"
        assert "no-store" in res.headers.get("cache-control", "")

    html = local_client.get("/console/").text
    assert 'id="pane-tickets"' in html
    assert 'id="pane-devices"' in html
    assert 'id="pane-settings"' in html
    assert 'id="device-dot"' in html
    assert 'id="device-charts-grid"' in html
    assert 'id="chart-context-menu"' in html
    assert 'data-cact="reset-axis"' in html
    assert "当前运行数据源" not in html
    assert "默认扫描" not in html
    assert 'id="channel-metrics-dialog"' in html
    assert 'id="datasource-mode-switch"' in html
    assert 'id="real-interface-panel"' in html
    assert 'id="real-db-probe-btn"' in html
    assert 'id="real-http-save-btn"' in html
    assert 'id="scan-sim-btn"' in html
    assert 'id="sim-floating-widget"' in html
    assert 'id="simw-fab"' in html
    assert 'id="simw-panel"' in html
    assert 'id="simw-scenario-chips"' in html
    assert 'aria-label="测试工具箱"' in html
    assert 'id="default-window-minutes"' in html
    assert 'id="tickets-thead"' in html
    for absent_id in (
        'class="interaction-hint"',
        'id="cm-live-badge"',
        'id="simw-device"',
        'id="simw-speed-group"',
        'id="simw-badge"',
        'id="pane-devtools"',
        'id="sample-incident-select"',
        'id="settings-dialog"',
        'id="palette-presets"',
        'id="console-hue-panel"',
        'id="open-settings-btn"',
        'id="refresh-archives-btn"',
        'id="refresh-sessions-btn"',
        'id="device-freshness-pill"',
        'id="open-sim-link"',
    ):
        assert absent_id not in html

    # 验证 console.css 引用的所有 CSS 变量均已明确定义，杜绝透明弹窗或浅色文字不可见问题
    import re

    tokens_css = Path("src/frontend/web/tokens.css").read_text(encoding="utf-8")
    console_css = local_client.get("/console/console.css").text
    defined_vars = set(re.findall(r"(--[a-z0-9-]+)\s*:", tokens_css + "\n" + console_css))
    used_vars = set(re.findall(r"var\((--[a-z0-9-]+)\)", console_css))
    missing_vars = used_vars - defined_vars
    assert not missing_vars, f"console.css 存在未定义变量: {missing_vars}"
    assert '.btn-secondary[aria-pressed="true"]' in console_css

    console_js = local_client.get("/console/console.js").text
    assert '["INPUT", "TEXTAREA", "SELECT"].includes(ae.tagName)' in console_js
    assert "?include_resolved=${appState.includeResolved}" in console_js
    assert "✓ 含已消除" in console_js
    assert "clampAxisToDataBounds" in console_js
    assert "earliestMs" in console_js
    assert "mergeSeriesPoints(st.points, fetched" in console_js

    boot = local_client.get("/api/console/bootstrap")
    assert boot.status_code == 200
    payload = boot.json()
    assert payload["version"] == __version__
    assert payload["connection"]["lan_key"] == TEST_LAN_KEY
    assert f"v={payload['connection']['apk_version']}" in payload["connection"]["apk_url"]
    assert "<svg" in payload["connection"]["pair_qr_svg"]
    assert "<svg" in payload["connection"]["apk_qr_svg"]
    assert "sample_templates" not in payload
    assert "collector" not in payload
    assert payload["health"]["live_scada_points"] == 0
    assert payload["settings"]["default_window_minutes"] == 15
    assert payload["alerts"]["schema"]["protocol"] == "centripump.ticket.v1"
    assert len(payload["alerts"]["schema"]["columns"]) == 7

    # 可调默认显示范围持久化
    disp_res = local_client.post(
        "/api/console/settings/display",
        json={"default_window_minutes": 60},
    )
    assert disp_res.status_code == 200
    assert disp_res.json()["default_window_minutes"] == 60
    assert local_client.get("/api/console/settings").json()["default_window_minutes"] == 60

    # 真实模式下模拟浮窗指令接口拒绝执行（400）
    sim_act_denied = local_client.post(
        "/api/console/settings/simulator/action",
        json={"action": "set_speed", "speed_multiplier": 5},
    )
    assert sim_act_denied.status_code == 400

    with TestClient(app, client=("192.168.90.88", 50124)) as remote_client:
        headers = {"X-PHM-Key": TEST_LAN_KEY}
        assert remote_client.get("/console", headers=headers).status_code == 403
        assert remote_client.get("/api/console/bootstrap", headers=headers).status_code == 403
        assert remote_client.get("/api/console/alerts", headers=headers).status_code == 403
        assert remote_client.get("/api/console/logs", headers=headers).status_code == 403
        assert remote_client.get("/api/console/archives", headers=headers).status_code == 403
        assert remote_client.post("/api/console/devices", json={"device_id": "P1"}, headers=headers).status_code == 403
        assert remote_client.post("/api/console/lan/rotate-key", json={}, headers=headers).status_code == 403


def test_manual_and_supervisory_incidents_ack_notes_and_csv_export(console_env) -> None:
    local_client, app, _, _ = console_env

    manual_res = local_client.post(
        "/api/console/incidents",
        json={
            "device_id": "PUMP-IS100-80-160-01",
            "severity": "CRITICAL",
            "code": "HSE-HOT-01",
            "title": "安全员红外复测轴承箱 83℃",
            "detail": "已申请停泵挂牌",
            "reporter": "安全员李工",
            "source": "MANUAL_SAFETY",
        },
    )
    assert manual_res.status_code == 200
    manual_inc = manual_res.json()["incident"]
    assert manual_inc["source"] == "MANUAL_SAFETY"
    assert manual_inc["status"] == "OPEN"

    with TestClient(app, client=("192.168.90.55", 51000)) as sys_client:
        unauth = sys_client.post(
            "/api/incidents/ingest",
            json={
                "device_id": "PUMP-IS100-80-160-01",
                "severity": "WARNING",
                "title": "未授权推送",
            },
        )
        assert unauth.status_code == 401

        auth_h = {"X-PHM-Key": TEST_LAN_KEY}
        first = sys_client.post(
            "/api/incidents/ingest",
            headers=auth_h,
            json={
                "device_id": "PUMP-IS100-80-160-01",
                "severity": "WARNING",
                "code": "DCS-DP-01",
                "title": "入口滤网压差偏高",
                "detail": "压差达到 0.042 MPa",
                "reporter": "DCS 监管接口",
                "external_ref": "DCS-EXT-9001",
            },
        )
        assert first.status_code == 200
        inc_id = first.json()["incident_id"]

        second = sys_client.post(
            "/api/incidents/ingest",
            headers=auth_h,
            json={
                "device_id": "PUMP-IS100-80-160-01",
                "severity": "CRITICAL",
                "code": "DCS-DP-01",
                "title": "入口滤网压差突破红线",
                "detail": "压差持续升至 0.068 MPa",
                "reporter": "DCS 监管接口",
                "external_ref": "DCS-EXT-9001",
            },
        )
        assert second.status_code == 200
        assert second.json()["incident_id"] == inc_id
        assert second.json()["severity"] == "CRITICAL"

        ack = local_client.post(
            f"/api/console/incidents/{inc_id}/status",
            json={"status": "ACKNOWLEDGED", "actor": "值班班长王工", "note": "已派人切换备用滤网"},
        )
        assert ack.status_code == 200
        assert ack.json()["incident"]["status"] == "ACKNOWLEDGED"
        assert ack.json()["incident"]["ack_by"] == "值班班长王工"
        assert ack.json()["incident"]["resolution_note"] == "已派人切换备用滤网"

        resolved = sys_client.post(f"/api/incidents/{inc_id}/resolve", headers=auth_h)
        assert resolved.status_code == 200
        assert resolved.json()["status"] == "RESOLVED"

    active_ids = {item["incident_id"] for item in local_client.get("/api/incidents", headers={"X-PHM-Console": "1"}).json()}
    assert manual_inc["incident_id"] in active_ids
    assert inc_id not in active_ids

    csv_resp = local_client.get("/api/console/alerts/export.csv?include_resolved=true")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers.get("content-type", "")
    assert "HSE-HOT-01" in csv_resp.text and "DCS-DP-01" in csv_resp.text


def test_gateway_ingest_validation_device_registry_freshness_and_csv_export(console_env) -> None:
    local_client, _, _, _ = console_env
    headers = {"X-PHM-Console": "1"}
    lan_headers = {"X-PHM-Key": TEST_LAN_KEY}

    # 1. 非法超界测点与 NaN 必须被拒绝返回 422
    bad_ingest = local_client.post(
        "/api/scada/ingest",
        headers=lan_headers,
        json={
            "frames": [
                {
                    "device_id": "PUMP-BAD-01",
                    "timestamp": "2026-11-24T10:00:00",
                    "flow_rate": 100.0,
                    "press_out": 0.31,
                    "press_in": 0.02,
                    "temp_de": 999.0,
                    "temp_nde": 44.0,
                    "vib_rms_de": 1.5,
                    "vib_rms_nde": 1.2,
                    "motor_current": 22.5,
                }
            ]
        },
    )
    assert bad_ingest.status_code == 422

    # 2. 登记泵台账并推送合法帧（含重复时间戳幂等更新）
    reg = local_client.post(
        "/api/console/devices",
        json={
            "device_id": "PUMP-B-02",
            "display_name": "2# 加氢进料泵",
            "location": "加氢装置东侧",
            "rated_flow": 120.0,
        },
    )
    assert reg.status_code == 200
    assert reg.json()["device"]["display_name"] == "2# 加氢进料泵"

    t0 = datetime(2026, 11, 20, 10, 0, 0)
    frames = []
    for i in range(40):
        ts = t0 + timedelta(seconds=5 * i)
        frames.append(
            {
                "device_id": "PUMP-B-02",
                "timestamp": ts.isoformat(),
                "flow_rate": 96.0,
                "press_out": 0.31,
                "press_in": 0.02,
                "temp_de": 72.0 + i * 0.35,
                "temp_nde": 44.0,
                "vib_rms_de": 4.6 + i * 0.02,
                "vib_rms_nde": 1.4,
                "motor_current": 22.8,
            }
        )
    ing1 = local_client.post("/api/scada/ingest", headers=lan_headers, json={"frames": frames})
    assert ing1.status_code == 200
    assert ing1.json()["inserted"] == 40
    assert ing1.json()["updated"] == 0

    ing2 = local_client.post("/api/scada/ingest", headers=lan_headers, json={"frames": frames[:5]})
    assert ing2.status_code == 200
    assert ing2.json()["inserted"] == 0
    assert ing2.json()["updated"] == 5

    devices = local_client.get("/api/scada/devices", headers=headers).json()
    b02 = next(d for d in devices if d["device_id"] == "PUMP-B-02")
    assert b02["display_name"] == "2# 加氢进料泵"
    assert b02["freshness"] == "ONLINE"
    assert b02["point_count"] == 40

    alerts = local_client.get("/api/console/alerts").json()
    assert any(a["device_id"] == "PUMP-B-02" and a["source"] == "SCADA_MONITOR" and a["severity"] == "CRITICAL" for a in alerts["items"])

    scada_csv = local_client.get("/api/console/scada/export.csv?device_id=PUMP-B-02&lookback_minutes=30")
    assert scada_csv.status_code == 200
    assert "PUMP-B-02" in scada_csv.text


def test_mobile_session_kick_persists_across_restart_and_key_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PHM_CHECKPOINT_DB", str(tmp_path / "sess_ckpt.db"))
    runtime_dir = tmp_path / "runtime_sess"
    (runtime_dir / "archives").mkdir(parents=True, exist_ok=True)
    responder = LanDiscoveryResponder(
        secret_key=TEST_LAN_KEY,
        lan_port=8765,
        discovery_port=0,
        version=__version__,
        bind_host="127.0.0.1",
    )
    app1 = create_app(runtime_dir=runtime_dir, lan_key=TEST_LAN_KEY, lan_port=8765, discovery_responder=responder)
    auth_headers = {
        "X-PHM-Device": "dev-phone-persist-01-apk",
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36",
    }

    with TestClient(app1, client=("127.0.0.1", 52001)) as c1:
        assert c1.post("/api/lan/auth", json={"key": TEST_LAN_KEY}, headers=auth_headers).status_code == 200
        sessions = c1.get("/api/console/mobile/sessions").json()["sessions"]
        assert len(sessions) == 1
        sid = sessions[0]["session_id"]
        assert c1.post(f"/api/console/mobile/sessions/{sid}/kick").status_code == 200

    # 重启生产实例后，被强踢终端依然拒绝接入（除非重新验证登录）
    app2 = create_app(runtime_dir=runtime_dir, lan_key=TEST_LAN_KEY, lan_port=8765, discovery_responder=responder)
    with TestClient(app2, client=("127.0.0.1", 52002)) as c2:
        assert c2.get("/api/health", headers={"X-PHM-Key": TEST_LAN_KEY, **auth_headers}).status_code == 401
        assert c2.post("/api/lan/auth", json={"key": TEST_LAN_KEY}, headers=auth_headers).status_code == 200

        new_key = "rotated-lan-secret-2026"
        rot = c2.post("/api/console/lan/rotate-key", json={"new_key": new_key})
        assert rot.status_code == 200
        assert (runtime_dir / ".lan_key").read_text(encoding="utf-8").strip() == new_key
        assert responder.secret_key == new_key

        old_probe = build_discovery_probe(TEST_LAN_KEY)
        assert handle_discovery_packet(old_probe, secret_key=responder.secret_key, lan_url="http://192.168.90.94:8765", version=__version__) is None
        new_probe = build_discovery_probe(new_key)
        reply = handle_discovery_packet(new_probe, secret_key=responder.secret_key, lan_url="http://192.168.90.94:8765", version=__version__)
        assert reply is not None
        assert verify_discovery_reply(reply, secret_key=new_key) == "http://192.168.90.94:8765"


def test_console_archives_audit_logs_and_system_endpoints(console_env) -> None:
    local_client, _, _, runtime_dir = console_env

    # 写入一份磁盘存档供主管控制台查看
    seed = create_initial_state(
        trace_id="sup-view-01",
        device_id="PUMP-PROD-09",
        start_time="2026-11-24T08:00:00",
        end_time="2026-11-24T08:30:00",
        user_query="密封微渗巡检复核",
    ).model_copy(
        update={
            "archive": ArchiveState(archived_at="2026-11-24T08:35:00", archive_sha256="a" * 64),
        }
    )
    (runtime_dir / "archives" / "sup-view-01.json").write_text(seed.model_dump_json(indent=2), encoding="utf-8")

    arcs = local_client.get("/api/console/archives")
    assert arcs.status_code == 200
    assert any(a["trace_id"] == "sup-view-01" for a in arcs.json())

    detail = local_client.get("/api/console/archives/sup-view-01")
    assert detail.status_code == 200
    assert detail.json()["summary"]["device_id"] == "PUMP-PROD-09"

    # 触发鉴权失败与台账变更审计记录
    local_client.post("/api/lan/auth", json={"key": "wrong-password"})
    local_client.post("/api/console/devices", json={"device_id": "PUMP-PROD-09", "display_name": "9# 泵"})

    logs_res = local_client.get("/api/console/logs?category=ALL&limit=50")
    assert logs_res.status_code == 200
    logs_data = logs_res.json()
    actions = {item["action"] for item in logs_data["audit_logs"]}
    assert {"SERVER_START", "LAN_AUTH_FAILED", "DEVICE_UPSERT"}.issubset(actions)
    assert isinstance(logs_data["app_log_tail"], list)

    sys_res = local_client.get("/api/console/system")
    assert sys_res.status_code == 200
    sys_data = sys_res.json()
    assert sys_data["storage"]["archives_count"] == 1
    assert sys_data["gateway_endpoints"]["scada_ingest"] == "POST /api/scada/ingest"
    assert local_client.get("/api/console/logs/export.csv").status_code == 200


def test_upstream_device_db_connector_minimal_schema_and_incremental_sync(
    console_env,
    tmp_path: Path,
) -> None:
    import sqlite3

    local_client, _, _, _ = console_env
    ext_db = tmp_path / "plant_plc_minimal.db"

    # 外部最小契约表：仅含 timestamp + 8 路浮点传感器列（不含 device_id / operating_state / alarm_code）
    with sqlite3.connect(ext_db) as conn:
        conn.execute(
            """
            CREATE TABLE pump_03_timeseries (
                timestamp TEXT PRIMARY KEY,
                flow_rate REAL NOT NULL,
                press_out REAL NOT NULL,
                press_in REAL NOT NULL,
                temp_de REAL NOT NULL,
                temp_nde REAL NOT NULL,
                vib_rms_de REAL NOT NULL,
                vib_rms_nde REAL NOT NULL,
                motor_current REAL NOT NULL
            )
            """
        )
        t0 = datetime(2026, 11, 24, 5, 50, 0)
        for i in range(12):
            conn.execute(
                "INSERT INTO pump_03_timeseries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (t0 + timedelta(seconds=5 * i)).isoformat(),
                    101.2,
                    0.315,
                    0.024,
                    45.8,
                    43.2,
                    1.36,
                    1.12,
                    22.0,
                ),
            )
        conn.commit()

    # 1. 连接探测通过
    probe = local_client.post(
        "/api/console/devices/test-db",
        json={
            "device_id": "PUMP-EXT-03",
            "source_db_url": str(ext_db),
            "source_table": "pump_03_timeseries",
        },
    )
    assert probe.status_code == 200, probe.text
    assert probe.json()["ok"] is True
    assert probe.json()["has_device_id_column"] is False

    # 2. 在台账中绑定上游数据库并执行首次增量拉取
    reg = local_client.post(
        "/api/console/devices",
        json={
            "device_id": "PUMP-EXT-03",
            "display_name": "3# 外部数据库直连泵",
            "source_db_url": str(ext_db),
            "source_table": "pump_03_timeseries",
            "sync_enabled": False,
            "sync_interval_sec": 10,
        },
    )
    assert reg.status_code == 200

    sync1 = local_client.post("/api/console/devices/PUMP-EXT-03/sync")
    assert sync1.status_code == 200, sync1.text
    assert sync1.json()["sync"]["inserted"] == 12
    assert count_live_telemetry("PUMP-EXT-03") == 12

    # 3. 外部数据库新增 3 帧后再次同步：仅拉取游标之后的新增帧
    with sqlite3.connect(ext_db) as conn:
        t1 = datetime(2026, 11, 24, 5, 51, 0)
        for i in range(3):
            conn.execute(
                "INSERT INTO pump_03_timeseries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (t1 + timedelta(seconds=5 * i)).isoformat(),
                    100.8,
                    0.314,
                    0.023,
                    46.1,
                    43.4,
                    1.40,
                    1.14,
                    22.1,
                ),
            )
        conn.commit()

    sync2 = local_client.post("/api/console/devices/PUMP-EXT-03/sync")
    assert sync2.status_code == 200
    assert sync2.json()["sync"]["inserted"] == 3
    assert sync2.json()["sync"]["updated"] == 0
    assert count_live_telemetry("PUMP-EXT-03") == 15


def test_maintenance_mode_suppression_and_full_shift_workorder_alarm_resolution_loop(
    console_env,
) -> None:
    local_client, _, _, _ = console_env
    lan_headers = {"X-PHM-Key": TEST_LAN_KEY}
    con_headers = {"X-PHM-Console": "1"}
    dev_id = "PUMP-MORNING-01"

    # 0. 验证检修挂牌模式抑制报警
    assert (
        local_client.post(
            "/api/console/devices",
            json={"device_id": "PUMP-MAINT-99", "operational_mode": "MAINTENANCE"},
        ).status_code
        == 200
    )
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": "PUMP-MAINT-99",
                        "timestamp": "2026-11-24T05:00:00",
                        "flow_rate": 95.0,
                        "press_out": 0.30,
                        "press_in": 0.02,
                        "temp_de": 88.0,
                        "temp_nde": 45.0,
                        "vib_rms_de": 5.8,
                        "vib_rms_nde": 1.6,
                        "motor_current": 24.0,
                    }
                ]
            },
        ).status_code
        == 200
    )
    maint_alerts = local_client.get("/api/console/alerts").json()
    assert not any(a["device_id"] == "PUMP-MAINT-99" for a in maint_alerts["items"])

    # 1. 昨晚 18:00 至早 06:00（12 小时夜班）稳态正常入库
    night_start = datetime(2026, 11, 23, 18, 0, 0)
    night_frames = [
        {
            "device_id": dev_id,
            "timestamp": (night_start + timedelta(minutes=15 * i)).isoformat(),
            "flow_rate": 100.4,
            "press_out": 0.312,
            "press_in": 0.022,
            "temp_de": 46.0,
            "temp_nde": 43.6,
            "vib_rms_de": 1.42,
            "vib_rms_nde": 1.15,
            "motor_current": 22.1,
            "operating_state": "NORMAL",
        }
        for i in range(49)
    ]
    assert local_client.post("/api/scada/ingest", headers=lan_headers, json={"frames": night_frames}).status_code == 200

    # 早 06:00 上班检查控制台：无数值报警或安全员未处理报警，SCADA 演绎模式查看昨晚 18:00 至现在 12 小时全正常
    morning_alerts = local_client.get("/api/console/alerts").json()
    assert morning_alerts["active_total"] == 0

    morning_series = local_client.get(
        f"/api/scada/series?device_id={dev_id}&mode=live&start_time=18:00",
        headers=con_headers,
    ).json()
    assert morning_series["start_time"] == "2026-11-23T18:00:00"
    assert morning_series["end_time"] == "2026-11-24T06:00:00"
    assert morning_series["summary"]["alarms"] == []

    # 2. 06:05 突发轴承超温超振报警
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": dev_id,
                        "timestamp": "2026-11-24T06:05:00",
                        "flow_rate": 96.5,
                        "press_out": 0.305,
                        "press_in": 0.019,
                        "temp_de": 84.8,
                        "temp_nde": 47.2,
                        "vib_rms_de": 5.3,
                        "vib_rms_nde": 1.6,
                        "motor_current": 23.8,
                        "operating_state": "CRITICAL",
                        "alarm_code": "TAHH-101;VAHH-102",
                    }
                ]
            },
        ).status_code
        == 200
    )

    spike_alerts = local_client.get("/api/console/alerts").json()
    scada_inc = next(a for a in spike_alerts["items"] if a["device_id"] == dev_id)
    inc_id = scada_inc["incident_id"]
    assert scada_inc["severity"] == "CRITICAL"
    assert scada_inc["telemetry_recovered"] is False

    # 点击报警查看完整详情弹窗数据（含触发峰值快照与错误分类）
    inc_detail = local_client.get(f"/api/console/incidents/{inc_id}").json()
    assert inc_detail["incident"]["peak_snapshot"]["max_temp_de"] == 84.8
    assert inc_detail["incident"]["error_category"] == "轴承温振异常"

    # 3. 工程师完成处理，06:15 实时数据恢复正常 -> 系统自动报警立即自动消除
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": dev_id,
                        "timestamp": "2026-11-24T06:15:00",
                        "flow_rate": 100.5,
                        "press_out": 0.313,
                        "press_in": 0.023,
                        "temp_de": 45.4,
                        "temp_nde": 43.2,
                        "vib_rms_de": 1.36,
                        "vib_rms_nde": 1.12,
                        "motor_current": 21.9,
                        "operating_state": "NORMAL",
                        "alarm_code": "NONE",
                    }
                ]
            },
        ).status_code
        == 200
    )

    after_recover = local_client.get("/api/console/alerts").json()
    assert not any(a["incident_id"] == inc_id for a in after_recover["items"])
    with_resolved = local_client.get("/api/console/alerts?include_resolved=true").json()
    rec_inc = next(a for a in with_resolved["items"] if a["incident_id"] == inc_id)
    assert rec_inc["status"] == "RESOLVED"

    # 4. 人工安全上报工单：测试待维修屏蔽、未填工单号禁止清除、填入工单号成功清除
    rep = local_client.post(
        "/api/console/incidents",
        json={
            "device_id": dev_id,
            "severity": "CRITICAL",
            "title": "驱动端机械密封滴漏明显",
            "reporter": "安全员李工",
            "source": "MANUAL_SAFETY",
        },
    )
    assert rep.status_code == 200
    man_inc_id = rep.json()["incident"]["incident_id"]
    assert rep.json()["incident"]["error_category"] == "机封渗漏异常"

    # 挂上待维修屏蔽：active_total 降为 0、held_count 为 1，且列表仍保留处于屏蔽中的条目
    hold_res = local_client.post(
        f"/api/console/incidents/{man_inc_id}/status",
        json={"status": "MAINTENANCE_HOLD", "note": "已挂牌停机检修"},
    )
    assert hold_res.status_code == 200
    assert hold_res.json()["alerts"]["active_total"] == 0
    assert hold_res.json()["alerts"]["held_count"] == 1
    assert any(a["incident_id"] == man_inc_id and a["status"] == "MAINTENANCE_HOLD" for a in hold_res.json()["alerts"]["items"])

    # 未填工单号严禁清除（422）
    assert local_client.post(f"/api/console/incidents/{man_inc_id}/status", json={"status": "RESOLVED"}).status_code == 422

    # 填入工单号直接清除
    clear_res = local_client.post(
        f"/api/console/incidents/{man_inc_id}/status",
        json={"status": "RESOLVED", "work_order_id": "WO-20261125-001", "note": "现场更换密封圈后复测无泄漏"},
    )
    assert clear_res.status_code == 200
    assert clear_res.json()["incident"]["status"] == "RESOLVED"
    assert clear_res.json()["incident"]["work_order_id"] == "WO-20261125-001"
    assert not any(a["incident_id"] == man_inc_id for a in local_client.get("/api/console/alerts").json()["items"])

    # 5. 测试 exact_window 空白背景区间与单通道计算指标接口
    empty_win = local_client.get(
        f"/api/scada/series?device_id={dev_id}&mode=inspect&exact_window=true&start_time=2026-11-23T10:00:00&end_time=2026-11-23T11:00:00",
        headers=con_headers,
    )
    assert empty_win.status_code == 200
    assert empty_win.json()["series"] == []
    assert empty_win.json()["start_time"] == "2026-11-23T10:00:00"
    assert empty_win.json()["end_time"] == "2026-11-23T11:00:00"

    metrics_res = local_client.get(
        f"/api/scada/channel-metrics?device_id={dev_id}&channel=temp_de&start_time=2026-11-23T18:00:00&end_time=2026-11-24T06:20:00",
        headers=con_headers,
    )
    assert metrics_res.status_code == 200
    m_data = metrics_res.json()
    assert m_data["sample_count"] == 51
    assert m_data["max"] == 84.8
    assert m_data["breach_trip_count"] >= 1

    # 6. 若后续 07:30 再次发生新的超限故障，系统能够立即生成新的未处理报警
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": dev_id,
                        "timestamp": "2026-11-24T07:30:00",
                        "flow_rate": 66.0,
                        "press_out": 0.24,
                        "press_in": -0.06,
                        "temp_de": 50.0,
                        "temp_nde": 45.0,
                        "vib_rms_de": 3.9,
                        "vib_rms_nde": 2.0,
                        "motor_current": 19.0,
                        "operating_state": "CRITICAL",
                        "alarm_code": "PALL-103",
                    }
                ]
            },
        ).status_code
        == 200
    )
    refire_alerts = local_client.get("/api/console/alerts").json()
    new_inc = next(a for a in refire_alerts["items"] if a["device_id"] == dev_id)
    assert new_inc["incident_id"] != inc_id
    assert new_inc["status"] == "OPEN"
    assert new_inc["error_category"] == "吸入汽蚀风险"


def test_console_device_delete_clears_registry_and_optional_telemetry(console_env) -> None:
    local_client, _, _, _ = console_env
    lan_headers = {"X-PHM-Key": TEST_LAN_KEY}

    assert (
        local_client.post(
            "/api/console/devices",
            json={"device_id": "PUMP-LEGACY-01", "display_name": "待清理占位设备"},
        ).status_code
        == 200
    )
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": "PUMP-LEGACY-01",
                        "timestamp": "2026-11-24T05:00:00",
                        "flow_rate": 100.0,
                        "press_out": 0.31,
                        "press_in": 0.02,
                        "temp_de": 45.0,
                        "temp_nde": 43.0,
                        "vib_rms_de": 1.4,
                        "vib_rms_nde": 1.1,
                        "motor_current": 22.0,
                    }
                ]
            },
        ).status_code
        == 200
    )
    assert count_live_telemetry("PUMP-LEGACY-01") == 1

    del_res = local_client.delete("/api/console/devices/PUMP-LEGACY-01?purge_telemetry=true")
    assert del_res.status_code == 200
    del_body = del_res.json()
    assert del_body["deleted"] is True
    assert del_body["purged_frames"] == 1
    assert count_live_telemetry("PUMP-LEGACY-01") == 0

    devs = local_client.get("/api/console/devices").json()
    assert not any(d["device_id"] == "PUMP-LEGACY-01" for d in devs)

    logs = local_client.get("/api/console/logs?category=CONSOLE").json()["audit_logs"]
    assert any(log["action"] == "DEVICE_DELETED" for log in logs)


def test_console_settings_datasource_switch_and_scan_ports(console_env) -> None:
    local_client, _, _, _ = console_env
    s = local_client.get("/api/console/settings")
    assert s.status_code == 200
    body = s.json()
    assert body["data_source_mode"] == "REAL"
    assert "assistant" in body
    assert "connection" in body

    scan = local_client.post("/api/console/settings/scan-simulators", json={"port_start": 59990, "port_end": 59992})
    assert scan.status_code == 200
    assert scan.json()["discovered"] == []

    # 切到未运行的测试工具端口范围应给出清晰 404
    miss = local_client.post(
        "/api/console/settings/datasource",
        json={"mode": "SIMULATOR", "sim_port_start": 59990, "sim_port_end": 59992},
    )
    assert miss.status_code == 404

    back_real = local_client.post("/api/console/settings/datasource", json={"mode": "REAL"})
    assert back_real.status_code == 200
    assert back_real.json()["data_source_mode"] == "REAL"


def test_console_real_interface_db_probe_import_and_http_config(console_env, tmp_path: Path) -> None:
    import sqlite3

    local_client, _, _, _ = console_env
    ext_db = tmp_path / "plant_real_hist.db"
    with sqlite3.connect(ext_db) as conn:
        conn.execute(
            """
            CREATE TABLE scada_telemetry (
                device_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                flow_rate REAL NOT NULL,
                press_out REAL NOT NULL,
                press_in REAL NOT NULL,
                temp_de REAL NOT NULL,
                temp_nde REAL NOT NULL,
                vib_rms_de REAL NOT NULL,
                vib_rms_nde REAL NOT NULL,
                motor_current REAL NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO scada_telemetry VALUES (?, ?, 98.5, 0.31, 0.02, 44.5, 42.1, 1.35, 1.12, 21.8)",
            ("PUMP-REAL-EXT-01", "2026-11-25T10:00:00"),
        )
        conn.commit()

    probe = local_client.post(
        "/api/console/settings/real-interface/db-probe",
        json={"db_url": str(ext_db), "table_name": "scada_telemetry"},
    )
    assert probe.status_code == 200
    assert probe.json()["devices"] == ["PUMP-REAL-EXT-01"]

    imp = local_client.post(
        "/api/console/settings/real-interface/db-import",
        json={
            "db_url": str(ext_db),
            "table_name": "scada_telemetry",
            "device_ids": ["PUMP-REAL-EXT-01"],
            "sync_interval_sec": 5,
            "sync_enabled": True,
        },
    )
    assert imp.status_code == 200
    assert any(d["device_id"] == "PUMP-REAL-EXT-01" and d["point_count"] == 1 for d in imp.json()["devices"])

    http_cfg = local_client.post(
        "/api/console/settings/real-interface/http",
        json={"http_url": "", "poll_sec": 10, "enabled": False, "test_now": False},
    )
    assert http_cfg.status_code == 200
    assert http_cfg.json()["settings"]["real_interface"]["http_poll_sec"] == 10


def test_console_scada_sse_stream_emits_incremental_frame_event(console_env) -> None:
    local_client, _, _, _ = console_env
    lan_headers = {"X-PHM-Key": TEST_LAN_KEY}
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": "PUMP-SSE-01",
                        "timestamp": "2026-11-25T10:00:00",
                        "flow_rate": 100.0,
                        "press_out": 0.31,
                        "press_in": 0.02,
                        "temp_de": 45.0,
                        "temp_nde": 43.0,
                        "vib_rms_de": 1.4,
                        "vib_rms_nde": 1.1,
                        "motor_current": 22.0,
                    },
                    {
                        "device_id": "PUMP-SSE-01",
                        "timestamp": "2026-11-25T10:00:01",
                        "flow_rate": 100.2,
                        "press_out": 0.312,
                        "press_in": 0.021,
                        "temp_de": 45.1,
                        "temp_nde": 43.1,
                        "vib_rms_de": 1.41,
                        "vib_rms_nde": 1.11,
                        "motor_current": 22.1,
                    },
                ]
            },
        ).status_code
        == 200
    )

    with local_client.stream(
        "GET",
        "/api/console/scada/stream?device_id=PUMP-SSE-01&after_ts=2026-11-25T10:00:00&max_events=1",
    ) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        raw_text = "".join(resp.iter_text())
    assert "event: frame" in raw_text
    assert "2026-11-25T10:00:01" in raw_text

    # 验证生产设备列表与序列均携带协议化 channels（含 danger_zones 与差异化 metrics_spec）
    devs = local_client.get("/api/console/devices").json()
    sse_dev = next(d for d in devs if d["device_id"] == "PUMP-SSE-01")
    assert len(sse_dev["channels"]) == 8
    by_key = {c["key"]: c for c in sse_dev["channels"]}
    assert {s["op"] for s in by_key["temp_de"]["metrics_spec"]} != {s["op"] for s in by_key["press_in"]["metrics_spec"]}
    assert any(s["op"] == "cavitation_risk" for s in by_key["press_in"]["metrics_spec"])
    assert any(s["op"] == "efficiency_proxy" for s in by_key["current"]["metrics_spec"])

    series = local_client.get(
        "/api/scada/series?device_id=PUMP-SSE-01&mode=live&lookback_minutes=15",
        headers=lan_headers,
    ).json()
    assert len(series["channels"]) == 8

    # 验证手机端经 LAN 鉴权亦可订阅 SSE、查看并操作工单
    with local_client.stream(
        "GET",
        "/api/scada/stream?device_id=PUMP-SSE-01&after_ts=2026-11-25T10:00:00&max_events=1",
        headers=lan_headers,
    ) as mob_sse:
        assert mob_sse.status_code == 200
        assert "2026-11-25T10:00:01" in "".join(mob_sse.iter_text())


def test_held_scada_alert_auto_resolves_when_device_recovers_and_lan_ticket_sync(console_env) -> None:
    local_client, _, _, _ = console_env
    lan_headers = {"X-PHM-Key": TEST_LAN_KEY}
    dev_id = "PUMP-HOLD-RECOVER-01"

    # 1. 触发 SCADA 自动报警
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": dev_id,
                        "timestamp": "2026-11-25T12:00:00",
                        "flow_rate": 72.0,
                        "press_out": 0.28,
                        "press_in": -0.04,
                        "temp_de": 83.0,
                        "temp_nde": 46.0,
                        "vib_rms_de": 4.9,
                        "vib_rms_nde": 1.8,
                        "motor_current": 27.5,
                        "operating_state": "CRITICAL",
                        "alarm_code": "TAHH-101",
                    }
                ]
            },
        ).status_code
        == 200
    )

    alerts1 = local_client.get("/api/alerts", headers=lan_headers).json()
    scada_inc = next(a for a in alerts1["items"] if a["device_id"] == dev_id and a["source"] == "SCADA_MONITOR")

    # 2. 通过 PC 或手机端挂起“待维修”屏蔽，立刻切换为 MAINTENANCE_HOLD（active_total=0, held_count=1）
    hold_res = local_client.post(
        f"/api/incidents/{scada_inc['incident_id']}/status?include_resolved=true",
        headers=lan_headers,
        json={"status": "MAINTENANCE_HOLD", "actor": "手机现场端", "note": "暂时挂起检修"},
    )
    assert hold_res.status_code == 200
    assert hold_res.json()["incident"]["status"] == "MAINTENANCE_HOLD"
    assert hold_res.json()["alerts"]["held_count"] == 1

    # 3. 持续处于超限危机期间，屏蔽抑制新发/重复报警
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": dev_id,
                        "timestamp": "2026-11-25T12:01:00",
                        "flow_rate": 73.0,
                        "press_out": 0.28,
                        "press_in": -0.04,
                        "temp_de": 81.5,
                        "temp_nde": 46.0,
                        "vib_rms_de": 4.7,
                        "vib_rms_nde": 1.8,
                        "motor_current": 27.0,
                        "operating_state": "CRITICAL",
                        "alarm_code": "TAHH-101",
                    }
                ]
            },
        ).status_code
        == 200
    )
    still_held = local_client.get("/api/console/alerts").json()
    assert still_held["held_count"] == 1
    assert still_held["active_total"] == 0

    # 4. 设备参数恢复稳态正常（危机已消除）：原本挂着待维修的系统报警也必须自动消除，held_count 归零且历史可查
    assert (
        local_client.post(
            "/api/scada/ingest",
            headers=lan_headers,
            json={
                "frames": [
                    {
                        "device_id": dev_id,
                        "timestamp": "2026-11-25T12:02:00",
                        "flow_rate": 100.5,
                        "press_out": 0.31,
                        "press_in": 0.02,
                        "temp_de": 45.0,
                        "temp_nde": 43.0,
                        "vib_rms_de": 1.3,
                        "vib_rms_nde": 1.1,
                        "motor_current": 22.0,
                        "operating_state": "NORMAL",
                        "alarm_code": "NONE",
                    }
                ]
            },
        ).status_code
        == 200
    )
    after_recover = local_client.get("/api/console/alerts").json()
    assert after_recover["active_total"] == 0
    assert after_recover["held_count"] == 0
    assert after_recover["items"] == []

    history_check = local_client.get("/api/alerts?include_resolved=true", headers=lan_headers).json()
    resolved_inc = next(a for a in history_check["items"] if a["incident_id"] == scada_inc["incident_id"])
    assert resolved_inc["status"] == "RESOLVED"


def test_console_mobile_session_delete_and_prune_preserves_lan_phone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PHM_CHECKPOINT_DB", str(tmp_path / "prune_ckpt.db"))
    runtime_dir = tmp_path / "runtime_prune"
    (runtime_dir / "archives").mkdir(parents=True, exist_ok=True)
    app = create_app(runtime_dir=runtime_dir, lan_key=TEST_LAN_KEY, lan_port=8765)

    with TestClient(app, client=("127.0.0.1", 53001)) as loop_client:
        assert 'id="prune-sessions-btn"' in loop_client.get("/console/").text
        assert loop_client.post(
            "/api/lan/auth",
            json={"key": TEST_LAN_KEY},
            headers={"X-PHM-Device": "dev-local-debug-1"},
        ).status_code == 200
        assert loop_client.post(
            "/api/lan/auth",
            json={"key": TEST_LAN_KEY},
            headers={"X-PHM-Device": "dev-local-debug-2"},
        ).status_code == 200

    with TestClient(app, client=("192.168.10.20", 53002)) as phone_client:
        assert phone_client.post(
            "/api/lan/auth",
            json={"key": TEST_LAN_KEY},
            headers={"X-PHM-Device": "dev-real-phone-apk", "User-Agent": "Android 15"},
        ).status_code == 200

    with TestClient(app, client=("127.0.0.1", 53003)) as console_client:
        sessions = console_client.get("/api/console/mobile/sessions").json()["sessions"]
        assert len(sessions) == 3
        d1 = next(s for s in sessions if "dev-local-debug-1" in s["device_key"])
        del_res = console_client.delete(f"/api/console/mobile/sessions/{d1['session_id']}")
        assert del_res.status_code == 200
        assert len(del_res.json()["sessions"]) == 2

        prune_res = console_client.post("/api/console/mobile/sessions/prune?include_loopback=true")
        assert prune_res.status_code == 200
        assert prune_res.json()["removed"] == 1
        remaining = prune_res.json()["sessions"]
        assert len(remaining) == 1
        assert remaining[0]["ip"] == "192.168.10.20"
        assert remaining[0]["device_label"] == "Android 原生壳"


def test_console_llm_providers_crud_isolation_and_hot_reload(
    console_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import urllib.error
    import urllib.request

    from src.sub_agents.manual_agent import manual_llm
    from src.utils import llm_client

    local_client, app, _, runtime_dir = console_env

    # 1. 页面包含多厂商模型接口配置表单控件
    html = local_client.get("/console/").text
    for marker in (
        'id="llm-config-card"',
        'id="llm-provider-chips"',
        'id="llm-provider-form"',
        'id="llm-base-url"',
        'id="llm-api-key"',
        'id="llm-key-toggle"',
        'id="llm-model"',
        'id="llm-vision-model"',
        'id="llm-test-btn"',
    ):
        assert marker in html

    # 2. 局域网非本机回环禁止访问模型密钥接口
    with TestClient(app, client=("192.168.1.88", 55001)) as remote_client:
        assert remote_client.get("/api/console/settings/llm").status_code == 403
        assert (
            remote_client.post(
                "/api/console/settings/llm",
                json={"provider_id": "openai", "api_key": "sk-forbidden"},
            ).status_code
            == 403
        )

    # 3. 保存通义千问（仅保存不启用）与 OpenAI（保存并启用），验证分厂商独立保存且脱敏不漏明文
    res_qwen = local_client.post(
        "/api/console/settings/llm",
        json={
            "provider_id": "qwen",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/",
            "api_key": "sk-qwen-secret-12345678",
            "model": "qwen-max",
            "vision_model": "qwen-vl-max",
            "activate": False,
        },
    )
    assert res_qwen.status_code == 200
    qwen_entry = next(p for p in res_qwen.json()["llm"]["providers"] if p["id"] == "qwen")
    assert qwen_entry["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert qwen_entry["has_api_key"] is True
    assert qwen_entry["has_saved_key"] is True
    assert qwen_entry["key_source"] == "saved"
    assert qwen_entry["api_key_masked"] == "sk-q••••5678"
    assert "sk-qwen-secret-12345678" not in res_qwen.text

    res_oai = local_client.post(
        "/api/console/settings/llm",
        json={
            "provider_id": "openai",
            "base_url": "https://proxy.example.com/v1",
            "api_key": "sk-openai-live-99887766",
            "model": "gpt-4.1-mini",
            "vision_model": "gpt-4o",
            "activate": True,
        },
    )
    assert res_oai.status_code == 200
    body_oai = res_oai.json()
    assert body_oai["llm"]["active_provider"] == "openai"
    assert body_oai["llm"]["active_model"] == "gpt-4.1-mini"
    assert body_oai["llm"]["active_configured"] is True
    assert body_oai["assistant"]["status"] == "READY"
    assert body_oai["assistant"]["llm_provider_label"] == "OpenAI"
    assert "sk-openai-live-99887766" not in res_oai.text

    # 验证运行时客户端与手册子图已热重载到 OpenAI
    active_cfg = llm_client.get_active_client_config()
    assert active_cfg["id"] == "openai"
    assert active_cfg["base_url"] == "https://proxy.example.com/v1"
    assert active_cfg["model"] == "gpt-4.1-mini"
    m_model, m_key, m_url, m_mode = manual_llm._resolve_active_manual_config()
    assert (m_model, m_key, m_url, m_mode) == (
        "gpt-4.1-mini",
        "sk-openai-live-99887766",
        "https://proxy.example.com/v1",
        "openai_compat",
    )

    # 4. 留空 api_key 仅改模型名时不覆盖既有密钥；同时 qwen 保存的密钥仍在
    res_keep = local_client.post(
        "/api/console/settings/llm",
        json={
            "provider_id": "openai",
            "base_url": "https://proxy.example.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
            "activate": True,
        },
    )
    assert res_keep.status_code == 200
    oai_after = next(p for p in res_keep.json()["llm"]["providers"] if p["id"] == "openai")
    assert oai_after["api_key_masked"] == "sk-o••••7766"
    assert oai_after["model"] == "gpt-4o-mini"
    qwen_still = next(p for p in res_keep.json()["llm"]["providers"] if p["id"] == "qwen")
    assert qwen_still["api_key_masked"] == "sk-q••••5678"

    # 5. 非法 URL 返回 422
    bad_url = local_client.post(
        "/api/console/settings/llm",
        json={"provider_id": "custom", "base_url": "ftp://bad.host", "model": "m1"},
    )
    assert bad_url.status_code == 422

    # 6. 连通测试接口：成功与 401 鉴权失败均返回清晰结果
    class _FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, _n=-1): return b'{"choices":[{"message":{"content":"ok"}}]}'

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=12.0: _FakeResp())
    ok_test = local_client.post(
        "/api/console/settings/llm/test",
        json={"provider_id": "openai"},
    )
    assert ok_test.status_code == 200
    assert ok_test.json()["ok"] is True
    assert ok_test.json()["status_code"] == 200

    def _raise_401(req, timeout=12.0):
        raise urllib.error.HTTPError(
            req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":"invalid_api_key"}')
        )

    monkeypatch.setattr(urllib.request, "urlopen", _raise_401)
    fail_test = local_client.post(
        "/api/console/settings/llm/test",
        json={"provider_id": "openai"},
    )
    assert fail_test.status_code == 200
    assert fail_test.json()["ok"] is False
    assert fail_test.json()["status_code"] == 401
    assert "401" in fail_test.json()["detail"]

    # 7. 清除密钥并验证审计日志不含任何明文密钥
    cleared = local_client.post(
        "/api/console/settings/llm",
        json={"provider_id": "qwen", "clear_api_key": True},
    )
    assert cleared.status_code == 200
    qwen_cleared = next(p for p in cleared.json()["llm"]["providers"] if p["id"] == "qwen")
    assert qwen_cleared["has_saved_key"] is False

    logs_text = local_client.get("/api/console/logs").text
    assert "sk-qwen-secret-12345678" not in logs_text
    assert "sk-openai-live-99887766" not in logs_text
    assert (runtime_dir / ".llm_providers.json").is_file()

    # 恢复默认进程客户端配置，避免污染后续测试
    llm_client.reload_llm_clients()
