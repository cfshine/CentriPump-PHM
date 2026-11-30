"""平行外部现场接口模拟器（src/devtools）隔离性、历史库契约、故障演绎与公开接口联动测试。"""

from __future__ import annotations

from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest

from src.centripump_phm import __version__
from src.devtools.plant_simulator import VirtualPlantSimulator
from src.devtools.server import create_devtools_app
from src.frontend.api import create_app
from src.frontend.db_connector import probe_upstream_database, sync_device_from_upstream
from src.frontend.lan import LanDiscoveryResponder
from src.frontend.telemetry_store import count_live_telemetry

TEST_LAN_KEY = "sim-plant-gateway-key-2026"


def test_devtools_strict_isolation_from_production_internals() -> None:
    """断言 src/devtools 无前端 UI 文件、零导入 src.frontend、零直接触碰生产库或控制台内部接口。"""
    devtools_dir = Path("src/devtools")
    assert not (devtools_dir / "replay_engine.py").exists()
    assert not (devtools_dir / "static").exists()

    for path in devtools_dir.rglob("*.py"):
        if not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for lineno, line in enumerate(lines, start=1):
            stripped = line.strip()
            # 跳过模块文档/注释中的禁止声明，仅审查可执行/引用语句
            if (
                stripped.startswith("#")
                or stripped.startswith("-")
                or "严禁" in stripped
                or "禁止" in stripped
            ):
                continue
            assert "src.frontend" not in line, f"{path}:{lineno} 不得引用 src.frontend"
            assert "scada.db" not in line, f"{path}:{lineno} 不得触碰生产 scada.db"
            assert "ops.db" not in line, f"{path}:{lineno} 不得触碰生产 ops.db"
            assert "incidents.db" not in line, f"{path}:{lineno} 不得触碰生产 incidents.db"
            assert "/api/console" not in line, f"{path}:{lineno} 不得调用控制台私有接口"


def _make_prod_http_post(prod_client: TestClient):
    def _post(url: str, payload: dict, headers: dict[str, str]) -> dict:
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        res = prod_client.post(path, json=payload, headers=headers)
        if not res.is_success:
            raise RuntimeError(f"HTTP {res.status_code}: {res.text}")
        return res.json()

    return _post


@pytest.fixture()
def isolated_plant_and_prod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PHM_CHECKPOINT_DB", str(tmp_path / "sim_ckpt.db"))
    runtime_dir = tmp_path / "prod_runtime"
    (runtime_dir / "archives").mkdir(parents=True, exist_ok=True)
    responder = LanDiscoveryResponder(
        secret_key=TEST_LAN_KEY,
        lan_port=8765,
        discovery_port=0,
        version=__version__,
        bind_host="127.0.0.1",
    )
    prod_app = create_app(
        runtime_dir=runtime_dir,
        lan_key=TEST_LAN_KEY,
        lan_port=8765,
        discovery_responder=responder,
    )
    hist_db = tmp_path / "sim_plant_historian.db"

    with TestClient(prod_app, client=("127.0.0.1", 50201)) as prod_client:
        sim_app = create_devtools_app(
            historian_db_path=hist_db,
            target_url="http://127.0.0.1:8765",
            api_key=TEST_LAN_KEY,
            gateway_push_enabled=False,
            auto_start=False,
            http_post_fn=_make_prod_http_post(prod_client),
        )
        with TestClient(sim_app, client=("127.0.0.1", 50202)) as sim_client:
            yield sim_client, prod_client, hist_db, runtime_dir


def test_simulator_seeds_historian_db_compatible_with_upstream_sync(isolated_plant_and_prod) -> None:
    sim_client, prod_client, hist_db, _ = isolated_plant_and_prod

    root_info = sim_client.get("/").json()
    assert root_info["service"] == "centripump-plant-simulator"
    assert root_info["mode"] == "headless"

    ping = sim_client.get("/api/sim/ping").json()
    assert len(ping["fault_modes"]) >= 6
    assert len(ping["sis_templates"]) >= 3
    sim_devs = sim_client.get("/api/sim/devices").json()
    assert len(sim_devs[0]["channels"]) == 8
    for ch in sim_devs[0]["channels"]:
        assert "danger_zones" in ch
        assert len(ch["metrics_spec"]) >= 5
    assert ping["service"] == "centripump-plant-simulator"
    assert len(ping["pumps"]) == 2
    assert ping["pumps"][0]["location"]

    # 无头模拟器独立数据与指标 API
    s_devs = sim_client.get("/api/sim/devices").json()
    assert len(s_devs) == 2
    empty_win = sim_client.get(
        "/api/sim/series?device_id=PUMP-IS100-80-160-01&mode=inspect&exact_window=true&start_time=2026-11-23T10:00:00&end_time=2026-11-23T11:00:00"
    ).json()
    assert empty_win["series"] == []
    cm = sim_client.get(
        "/api/sim/channel-metrics?device_id=PUMP-IS100-80-160-01&channel=temp_de&start_time=2026-11-24T05:00:00&end_time=2026-11-24T06:00:00"
    ).json()
    assert cm["sample_count"] > 100
    assert cm["mean"] is not None

    # 验证绝对时间戳对齐降采样：起始移动数秒，同一时间桶内采样点完全一致（消除奇偶闪烁）
    s1 = sim_client.get(
        "/api/sim/series?device_id=PUMP-IS100-80-160-01&mode=inspect&exact_window=true&start_time=2026-11-23T18:00:00&end_time=2026-11-24T06:00:00"
    ).json()["series"]
    s2 = sim_client.get(
        "/api/sim/series?device_id=PUMP-IS100-80-160-01&mode=inspect&exact_window=true&start_time=2026-11-23T18:00:05&end_time=2026-11-24T06:00:05"
    ).json()["series"]
    # 中段（避开首尾边界桶）时间戳应严格重合，不再奇偶跳变
    mid1 = [p["ts"] for p in s1[10:-10]]
    mid2 = [p["ts"] for p in s2[10:-10]]
    assert len(set(mid1) & set(mid2)) >= min(len(mid1), len(mid2)) * 0.9

    # 验证 /api/sim/delta 增量查询
    sim_client.post("/api/sim/action", json={"action": "step_frames", "frames": 2})
    delta = sim_client.get(
        "/api/sim/delta?device_id=PUMP-IS100-80-160-01&after_ts=2026-11-24T06:00:00"
    ).json()
    assert len(delta["frames"]) >= 2

    state = sim_client.get("/api/sim/state").json()
    sim_info = state["simulator"]
    assert Path(sim_info["historian_db_path"]) == hist_db
    assert len(sim_info["pumps"]) == 2
    pump_ids = {p["device_id"] for p in sim_info["pumps"]}
    assert pump_ids == {"PUMP-IS100-80-160-01", "PUMP-IS100-80-160-02"}

    # 独立模拟器生成 12 小时基线，此时生产端仍保持 0 帧冷启动
    assert count_live_telemetry() == 0
    with sqlite3.connect(hist_db) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM scada_telemetry").fetchone()[0]
    assert cnt >= 12 * 720 * 2

    # 生产数据库连接器按外部表契约探测并增量拉取模拟器历史库
    probe = probe_upstream_database(str(hist_db), device_id="PUMP-IS100-80-160-01", table_name="scada_telemetry")
    assert probe["ok"] is True
    assert probe["matching_rows"] >= 8640

    sync_res = sync_device_from_upstream(
        {
            "device_id": "PUMP-IS100-80-160-01",
            "source_db_url": str(hist_db),
            "source_table": "scada_telemetry",
            "sync_cursor_ts": "2026-11-24T05:00:00",
        },
        batch_limit=5000,
    )
    assert sync_res["inserted"] > 700
    assert count_live_telemetry("PUMP-IS100-80-160-01") == sync_res["inserted"]


def test_simulator_fault_injection_gateway_push_sis_alarm_and_isolated_reset(
    isolated_plant_and_prod,
) -> None:
    sim_client, prod_client, hist_db, _ = isolated_plant_and_prod

    # 1. 开启 HTTP 网关实时推送（仅走公开 POST /api/scada/ingest + X-PHM-Key）
    cfg = sim_client.post(
        "/api/sim/action",
        json={"action": "configure_gateway", "push_enabled": True, "api_key": TEST_LAN_KEY},
    )
    assert cfg.status_code == 200
    assert cfg.json()["simulator"]["gateway_push_enabled"] is True

    # 2. 切入轴承干磨并推进数帧平滑逼近峰值，随后再切回稳态恢复
    sim_client.post(
        "/api/sim/action",
        json={
            "action": "set_pump_fault",
            "device_id": "PUMP-IS100-80-160-01",
            "fault_mode": "BEARING_DRY",
            "emit_immediately": True,
        },
    )
    dry = sim_client.post(
        "/api/sim/action",
        json={"action": "step_frames", "frames": 6},
    ).json()
    p1_dry = next(p for p in dry["simulator"]["pumps"] if p["device_id"] == "PUMP-IS100-80-160-01")
    assert p1_dry["fault_mode"] == "BEARING_DRY"
    assert p1_dry["temp_de"] >= 80.0
    assert p1_dry["vib_rms_de"] >= 4.5

    alerts_after_dry = prod_client.get("/api/console/alerts").json()
    assert any(
        a["device_id"] == "PUMP-IS100-80-160-01" and a["source"] == "SCADA_MONITOR"
        for a in alerts_after_dry["items"]
    )

    # 恢复 NORMAL 并多步推进至稳态
    sim_client.post(
        "/api/sim/action",
        json={
            "action": "set_pump_fault",
            "device_id": "PUMP-IS100-80-160-01",
            "fault_mode": "NORMAL",
            "emit_immediately": True,
        },
    )
    recovered = sim_client.post(
        "/api/sim/action",
        json={"action": "step_frames", "frames": 8},
    ).json()
    p1_ok = next(p for p in recovered["simulator"]["pumps"] if p["device_id"] == "PUMP-IS100-80-160-01")
    assert p1_ok["temp_de"] < 55.0
    assert p1_ok["vib_rms_de"] < 2.2
    # 恢复稳态后，SCADA 自动报警自动消除
    alerts_after_recover = prod_client.get("/api/console/alerts").json()
    assert not any(
        a["device_id"] == "PUMP-IS100-80-160-01" and a["source"] == "SCADA_MONITOR"
        for a in alerts_after_recover["items"]
    )

    # 3. 补推最近 1 小时历史帧至生产后端
    push_hist = sim_client.post(
        "/api/sim/action",
        json={"action": "push_history", "device_id": "PUMP-IS100-80-160-02", "hours": 1},
    ).json()
    assert push_hist["push_result"]["pushed_frames"] > 700
    assert count_live_telemetry("PUMP-IS100-80-160-02") > 700

    # 4. 带 X-PHM-Simulator 头的 SIS 报警绝不污染真实生产域 incidents.db
    sis_resp = sim_client.post(
        "/api/sim/action",
        json={"action": "send_sis_alarm", "template_id": "tpl_sis_seal_leak", "device_id": "PUMP-IS100-80-160-02"},
    )
    assert sis_resp.status_code == 200
    sis_res = sis_resp.json()
    inc_id = sis_res["sis_result"]["incident_id"]
    real_alerts = prod_client.get("/api/console/alerts").json()
    assert not any(a["incident_id"] == inc_id for a in real_alerts["items"])

    sim_client.post(
        "/api/sim/action",
        json={"action": "clear_sis_alarm", "incident_id": inc_id},
    )

    # 5. 重置模拟现场：仅重置 sim_plant_historian.db，生产库测点完全不受影响
    prod_before_reset = count_live_telemetry("PUMP-IS100-80-160-02")
    reset_res = sim_client.post(
        "/api/sim/action",
        json={"action": "reset_plant", "seed_hours": 1},
    ).json()
    assert count_live_telemetry("PUMP-IS100-80-160-02") == prod_before_reset
    p1_reset = next(p for p in reset_res["simulator"]["pumps"] if p["device_id"] == "PUMP-IS100-80-160-01")
    assert p1_reset["fault_mode"] == "NORMAL"
    assert hist_db.exists()


def test_simulator_scenario_preset_updates_clock_triggers_and_auto_resolves_preserving_history(
    isolated_plant_and_prod,
    tmp_path: Path,
) -> None:
    from datetime import datetime
    from src.frontend.incidents import IncidentStore, _evaluate_records_alert

    sim_client, _, _, _ = isolated_plant_and_prod
    ping = sim_client.get("/api/sim/ping").json()
    assert len(ping["scenarios"]) >= 5
    old_clock = datetime.fromisoformat(sim_client.get("/api/sim/state").json()["simulator"]["sim_clock"])

    # 1. 点击真实场景预设：更新模拟时钟至当前时间，生成前导爬坡历史并入预警态
    sc_res = sim_client.post(
        "/api/sim/action",
        json={"action": "apply_scenario", "scenario_id": "bearing_dry_episode", "device_id": "PUMP-IS100-80-160-01"},
    )
    assert sc_res.status_code == 200
    sim_state = sc_res.json()["simulator"]
    new_clock = datetime.fromisoformat(sim_state["sim_clock"])
    assert new_clock >= old_clock
    assert new_clock.date() == datetime.now().date()
    assert sim_state["active_scenario"] == "bearing_dry_episode"

    sim_inc = IncidentStore(tmp_path / "scenario_incidents.db")
    p1_init = next(p for p in sim_state["pumps"] if p["device_id"] == "PUMP-IS100-80-160-01")
    assert p1_init["temp_de"] >= 70.0
    det_warn = _evaluate_records_alert("PUMP-IS100-80-160-01", [p1_init | {"timestamp": sim_state["sim_clock"]}])
    assert det_warn is not None
    sim_inc.upsert_scada_monitor_incident(**det_warn)

    # 2. 演进峰值阶段：自动升温越过停机红线升级为 CRITICAL
    peak_res = sim_client.post("/api/sim/action", json={"action": "step_frames", "frames": 10}).json()
    p1_peak = next(p for p in peak_res["simulator"]["pumps"] if p["device_id"] == "PUMP-IS100-80-160-01")
    assert p1_peak["temp_de"] >= 80.0
    det_crit = _evaluate_records_alert("PUMP-IS100-80-160-01", [p1_peak | {"timestamp": peak_res["simulator"]["sim_clock"]}])
    assert det_crit is not None and det_crit["severity"] == "CRITICAL"
    _, trans = sim_inc.upsert_scada_monitor_incident(**det_crit)
    assert trans in ("ESCALATED", "UPDATED")

    # 3. 演进过 25 帧自动恢复 NORMAL：活动报警自动消除，但历史记录永久保留
    rec_res = sim_client.post("/api/sim/action", json={"action": "step_frames", "frames": 30}).json()
    p1_ok = next(p for p in rec_res["simulator"]["pumps"] if p["device_id"] == "PUMP-IS100-80-160-01")
    assert p1_ok["fault_mode"] == "NORMAL"
    assert p1_ok["operating_state"] == "NORMAL"
    assert p1_ok["temp_de"] < 60.0
    assert _evaluate_records_alert("PUMP-IS100-80-160-01", [p1_ok | {"timestamp": rec_res["simulator"]["sim_clock"]}]) is None
    sim_inc.resolve_open_scada_incident(
        "PUMP-IS100-80-160-01",
        resolved_through_ts=rec_res["simulator"]["sim_clock"],
        note="模拟设备实时监测已恢复稳态，系统自动消除",
    )
    assert sim_inc.list_incidents(include_resolved=False) == []
    hist = sim_inc.list_incidents(include_resolved=True)
    assert len(hist) == 1 and hist[0]["status"] == "RESOLVED"
