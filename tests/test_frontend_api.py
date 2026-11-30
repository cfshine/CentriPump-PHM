"""局域网唯一通道、访问密钥鉴权、可点击逻辑链存档与红色高危通知接口测试（Schema 5.0）。"""

from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient
from langchain_core.documents import Document
import pytest

from rules import thresholds
from src.centripump_phm import __version__
from src.frontend.api import create_app
from src.frontend.lan import (
    LanDiscoveryResponder,
    build_discovery_probe,
    discover_lan_server,
    handle_discovery_packet,
)
from src.orchestrator import logic_chain, nodes
from src.schemas.state import (
    AlertSeverity,
    AlertState,
    ArchiveState,
    Confidence,
    DataDescription,
    EvidenceKind,
    EvidenceRef,
    FailureMode,
    FailureModeProposal,
    RecommendedAction,
    create_initial_state,
)
from src.sub_agents.data_agent import data_nodes
from src.sub_agents.manual_agent import manual_agent
from src.sub_agents.manual_agent.manual_llm import SubQuestion
from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
from src.sub_agents.manual_agent.retriever import MultiRetrievalResult

TEST_LAN_KEY = "test-lan-secret-key-2026"


@pytest.fixture()
def runtime_dir(tmp_path: Path) -> Path:
    rdir = tmp_path / "runtime_jobs"
    (rdir / "archives").mkdir(parents=True, exist_ok=True)
    return rdir


@pytest.fixture()
def client(tmp_path: Path, runtime_dir: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PHM_CHECKPOINT_DB", str(tmp_path / "ui_test_ckpt.db"))
    app = create_app(runtime_dir=runtime_dir, lan_key=TEST_LAN_KEY, lan_port=8765)
    with TestClient(app) as tc:
        yield tc


@pytest.fixture()
def auth_headers() -> dict[str, str]:
    return {"X-PHM-Key": TEST_LAN_KEY}


def test_static_markup_has_archive_logic_chain_dual_mode_telemetry_and_workorder_dialog(client: TestClient) -> None:
    for path in ("/", "/tokens.css", "/styles.css", "/themes.js", "/vendor/jsqr.js", "/app.js"):
        resp = client.get(path)
        assert resp.status_code == 200, f"Asset {path} failed with {resp.status_code}"

    themes_text = client.get("/themes.js").text
    assert "CentriPumpNative" in themes_text
    assert "jsQR" in client.get("/vendor/jsqr.js").text

    html = client.get("/").text
    for required_id in (
        'id="pane-assistant"',
        'id="chat-form"',
        'id="chat-input"',
        'id="chat-file-input"',
        'id="chat-device-select"',
        'id="chat-device-pill"',
        'id="chat-device-label"',
        'id="chat-lookback-wrap"',
        'id="chat-lookback"',
        "30分钟以内",
        'id="image-preview-dialog"',
        'id="qr-targets"',
        'id="qr-rescan-btn"',
        'id="history-drawer"',
        'id="history-list"',
        'id="pane-tickets"',
        'id="mobile-toggle-resolved-btn"',
        'id="mobile-open-report-btn"',
        'id="pane-devices"',
        'id="mobile-charts-grid"',
        'id="mobile-device-wo-btn"',
        'id="auth-dialog"',
        'id="close-auth-btn"',
        'id="auth-scan-btn"',
        'id="auth-origin-input"',
        'id="auth-key-input"',
        'id="qr-scan-dialog"',
        'id="qr-video"',
        'id="qr-file-input"',
        'id="danger-alert-dialog"',
        'id="ack-danger-btn"',
        'id="mobile-workorder-dialog"',
        'id="mobile-metrics-dialog"',
        'id="manual-dialog"',
        'id="settings-dialog"',
        'id="appearance-modes"',
        '<search',
    ):
        assert required_id in html

    for forbidden in (
        "导出报告",
        "case-resolve-btn",
        "已结案",
        "排查中",
        "离线",
        "门禁",
        "palette-presets",
        "palette-hue-panel",
        "hue-slider",
        "diag-clear-window-btn",
        "chat-context-bar",
        "不绑定设备（纯问答）",
        "回溯 30 分钟",
        "给智能助理发消息",
        "连接 PC 端",
    ):
        assert forbidden not in html

    # 验证 mobile styles.css 引用的所有 CSS 变量均已定义，杜绝透明弹窗
    import re

    tokens_css = Path("src/frontend/web/tokens.css").read_text(encoding="utf-8")
    styles_css = client.get("/styles.css").text
    defined_vars = set(re.findall(r"(--[a-z0-9-]+)\s*:", tokens_css + "\n" + styles_css))
    used_vars = set(re.findall(r"var\((--[a-z0-9-]+)\)", styles_css))
    missing_vars = used_vars - defined_vars
    assert not missing_vars, f"styles.css 存在未定义变量: {missing_vars}"

    js_text = client.get("/app.js").text
    for forbidden_js in ("导出报告", "/api/cases", "case-resolve-btn", "paletteColors", "hueToSeedHex"):
        assert forbidden_js not in js_text
    assert "CentriPumpNative" in js_text
    assert "__phmHandleBack" in js_text
    assert "/api/work-orders" in js_text
    assert "/api/alerts" in js_text
    assert "/api/scada/stream" in js_text
    assert "/stream" in js_text
    assert "classifyQrPayload" in js_text
    assert "loading-spinner" in styles_css
    assert "isComposing" in js_text
    assert "keyCode === 229" in js_text
    assert 'id="mobile-chart-context-menu"' in html
    assert "clampMobileAxisToDataBounds" in js_text
    assert "openMobileChartContextMenu" in js_text
    assert "earliestMs" in js_text
    assert "liveLagMs" in js_text
    assert "activePointers" in js_text
    assert "longPressTimer" in js_text


def test_lan_ping_and_secret_key_authentication(client: TestClient) -> None:
    ping = client.get("/api/lan/ping")
    assert ping.status_code == 200
    assert ping.json() == {"service": "centripump-phm", "version": __version__}

    pna = client.options(
        "/api/lan/ping",
        headers={
            "Origin": "http://localhost",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Private-Network": "true",
        },
    )
    assert pna.headers.get("access-control-allow-private-network") == "true"

    apk_resp = client.get("/api/lan/apk")
    assert apk_resp.status_code in (200, 404)
    if apk_resp.status_code == 200:
        assert apk_resp.headers.get("content-type", "").startswith("application/vnd.android.package-archive")
        assert "no-store" in apk_resp.headers.get("cache-control", "")

    assert client.get("/api/health").status_code == 401
    assert client.get("/api/archives").status_code == 401
    assert client.post("/api/lan/auth", json={"key": "wrong-key"}).status_code == 401

    login = client.post("/api/lan/auth", json={"key": TEST_LAN_KEY})
    assert login.status_code == 200
    assert login.json()["authenticated"] is True
    assert login.json()["version"] == __version__

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["live_scada_points"] == 0
    assert health.json()["device_count"] == 0
    assert health.json()["guide_chapters"] == 10
    assert client.get("/api/presets", headers={"X-PHM-Key": TEST_LAN_KEY}).status_code == 404


def test_udp_lan_auto_discovery_requires_valid_hmac() -> None:
    lan_url = "http://192.168.90.94:8765"
    bad_probe = build_discovery_probe("attacker-wrong-key", ts=1700000000)
    assert (
        handle_discovery_packet(
            bad_probe,
            secret_key=TEST_LAN_KEY,
            lan_url=lan_url,
            version=__version__,
            now_ts=1700000005,
        )
        is None
    )

    good_probe = build_discovery_probe(TEST_LAN_KEY, ts=1700000000)
    reply = handle_discovery_packet(
        good_probe,
        secret_key=TEST_LAN_KEY,
        lan_url=lan_url,
        version=__version__,
        now_ts=1700000005,
    )
    assert reply is not None

    responder = LanDiscoveryResponder(
        secret_key=TEST_LAN_KEY,
        lan_port=8765,
        discovery_port=0,
        version=__version__,
        bind_host="127.0.0.1",
    )
    responder.start()
    try:
        assert discover_lan_server("wrong-key", discovery_port=responder.bound_port, target_host="127.0.0.1", timeout=0.25) is None
        discovered = discover_lan_server(TEST_LAN_KEY, discovery_port=responder.bound_port, target_host="127.0.0.1", timeout=0.8)
        assert discovered is not None and discovered.endswith(":8765")
    finally:
        responder.stop()


def _seed_live_frames(client: TestClient, auth_headers: dict[str, str], start_iso: str, count: int) -> None:
    from datetime import datetime, timedelta

    base_dt = datetime.fromisoformat(start_iso)
    frames = []
    for i in range(count):
        ts = base_dt + timedelta(seconds=5 * i)
        degrading = ts >= datetime(2026, 9, 15, 9, 50, 0)
        frames.append(
            {
                "device_id": "PUMP-IS100-80-160-01",
                "timestamp": ts.isoformat(),
                "flow_rate": 98.0 if degrading else 100.0,
                "press_out": 0.31,
                "press_in": 0.02,
                "temp_de": 82.5 if degrading else 45.0,
                "temp_nde": 44.0,
                "vib_rms_de": 5.1 if degrading else 1.4,
                "vib_rms_nde": 1.3,
                "motor_current": 22.8,
                "operating_state": "WARNING" if degrading else "NORMAL",
                "alarm_code": "TAHH-101;VAHH-102" if degrading else "NONE",
            }
        )
    for offset in range(0, len(frames), 500):
        res = client.post(
            "/api/scada/ingest",
            json={"frames": frames[offset : offset + 500]},
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text


def test_archives_telemetry_and_manual_endpoints(
    client: TestClient,
    runtime_dir: Path,
    auth_headers: dict[str, str],
) -> None:
    seed = create_initial_state(
        trace_id="seed-danger-01",
        device_id="PUMP-IS100-80-160-01",
        start_time="2026-09-15T09:30:00",
        end_time="2026-09-15T10:20:00",
        user_query="驱动端轴承温度超限报警",
    ).model_copy(
        update={
            "alert": AlertState(
                severity=AlertSeverity.DANGER,
                popup_required=True,
                alert_id="seed-alert",
                title="高危安全提醒",
                hard_triggers=["驱动端温度 ≥ 80℃"],
            ),
            "archive": ArchiveState(archived_at="2026-11-21T12:00:00", archive_sha256="b" * 64),
        }
    )
    (runtime_dir / "archives" / "seed-danger-01.json").write_text(seed.model_dump_json(indent=2), encoding="utf-8")

    # 空库时 /api/telemetry 返回 200 空序列，且不再暴露 /api/presets
    assert client.get("/api/presets", headers=auth_headers).status_code == 404
    empty_tel = client.get("/api/telemetry?lookback_minutes=30", headers=auth_headers).json()
    assert empty_tel["raw_points"] == 0
    assert empty_tel["series"] == []

    archives = client.get("/api/archives", headers=auth_headers).json()
    assert len(archives) >= 1
    assert client.get("/api/cases", headers=auth_headers).status_code == 404

    target = next(c for c in archives if c["alert_severity"] == "DANGER")
    assert target["popup_required"] is True
    detail = client.get(f"/api/archives/{target['trace_id']}", headers=auth_headers).json()
    assert detail["summary"]["trace_id"] == target["trace_id"]
    assert "markdown" not in detail
    assert detail["state"]["alert"]["severity"] == "DANGER"
    assert detail["state"]["alert"]["popup_required"] is True

    # 通过生产网关推流 09:30:00 ~ 10:20:00（601 帧），校验实时与定点回溯查询
    _seed_live_frames(client, auth_headers, "2026-09-15T09:30:00", 601)

    live_15m = client.get("/api/telemetry?lookback_minutes=15", headers=auth_headers).json()
    assert live_15m["is_live"] is True
    assert live_15m["lookback_minutes"] == 15
    assert live_15m["raw_points"] == 181
    assert live_15m["device_status"]["freshness"] == "ONLINE"
    assert live_15m["latest_point"]["ts"] == live_15m["end_time"]

    fixed_50m = client.get("/api/telemetry?end_time=10:20:00&lookback_minutes=50", headers=auth_headers).json()
    assert fixed_50m["is_live"] is False
    assert fixed_50m["start_time"] == "2026-09-15T09:30:00"
    assert fixed_50m["end_time"] == "2026-09-15T10:20:00"
    assert fixed_50m["raw_points"] == 601

    chapters = client.get("/api/manual", headers=auth_headers).json()
    assert len(chapters) == 10
    hits = client.get("/api/manual/search?q=汽蚀", headers=auth_headers).json()
    assert len(hits) > 0


def test_dual_mode_telemetry_exploration_and_mobile_work_orders(
    client: TestClient,
    auth_headers: dict[str, str],
) -> None:
    from datetime import datetime, timedelta

    # 写入跨午夜 2026-11-23T18:00:00 ~ 2026-11-24T06:00:00（每 10 分钟 1 帧，共 73 帧）
    t0 = datetime(2026, 11, 23, 18, 0, 0)
    frames = [
        {
            "device_id": "PUMP-SHIFT-01",
            "timestamp": (t0 + timedelta(minutes=10 * i)).isoformat(),
            "flow_rate": 100.0,
            "press_out": 0.31,
            "press_in": 0.02,
            "temp_de": 46.0,
            "temp_nde": 43.5,
            "vib_rms_de": 1.4,
            "vib_rms_nde": 1.1,
            "motor_current": 22.0,
        }
        for i in range(73)
    ]
    assert client.post("/api/scada/ingest", json={"frames": frames}, headers=auth_headers).status_code == 200

    # 1. 演绎模式（mode=live）：右端锁死现在（06:00），左端输入跨午夜 "18:00" 自动回推至昨晚 18:00
    live_shift = client.get(
        "/api/telemetry?device_id=PUMP-SHIFT-01&mode=live&start_time=18:00",
        headers=auth_headers,
    ).json()
    assert live_shift["mode"] == "live"
    assert live_shift["is_live"] is True
    assert live_shift["start_time"] == "2026-11-23T18:00:00"
    assert live_shift["end_time"] == "2026-11-24T06:00:00"
    assert live_shift["raw_points"] == 73

    # 2. 查看模式（mode=inspect）：锁定区间 [20:00, 02:00]，后续新数据入库绝不改变查看区间
    insp_before = client.get(
        "/api/telemetry?device_id=PUMP-SHIFT-01&mode=inspect&start_time=2026-11-23T20:00:00&end_time=2026-11-24T02:00:00",
        headers=auth_headers,
    ).json()
    assert insp_before["mode"] == "inspect"
    assert insp_before["is_live"] is False
    assert insp_before["start_time"] == "2026-11-23T20:00:00"
    assert insp_before["end_time"] == "2026-11-24T02:00:00"

    # 新推入 06:10 帧：live 模式右端自动推进至 06:10，inspect 模式仍锁死在 02:00
    assert (
        client.post(
            "/api/scada/ingest",
            json={
                "frames": [
                    {
                        **frames[-1],
                        "timestamp": "2026-11-24T06:10:00",
                        "temp_de": 45.2,
                    }
                ]
            },
            headers=auth_headers,
        ).status_code
        == 200
    )
    live_after = client.get(
        "/api/telemetry?device_id=PUMP-SHIFT-01&mode=live&start_time=18:00",
        headers=auth_headers,
    ).json()
    assert live_after["end_time"] == "2026-11-24T06:10:00"

    insp_after = client.get(
        "/api/telemetry?device_id=PUMP-SHIFT-01&mode=inspect&start_time=2026-11-23T20:00:00&end_time=2026-11-24T02:00:00",
        headers=auth_headers,
    ).json()
    assert insp_after["start_time"] == "2026-11-23T20:00:00"
    assert insp_after["end_time"] == "2026-11-24T02:00:00"
    assert insp_after["raw_points"] == insp_before["raw_points"]

    # 3. 手机端提交现场完工工单并自动捕获修后快照
    wo_res = client.post(
        "/api/work-orders",
        headers=auth_headers,
        json={
            "device_id": "PUMP-SHIFT-01",
            "work_type": "CORRECTIVE",
            "status": "COMPLETED",
            "engineer": "张工",
            "fault_summary": "驱动端油位偏低导致轴承干磨温升",
            "actions_taken": "切泵执行 LOTO，补充 VG46 润滑油并复测轴承温度恢复 45.2℃",
            "parts_used": "VG46 润滑油 400mL",
        },
    )
    assert wo_res.status_code == 200
    wo = wo_res.json()
    assert wo["work_order_id"].startswith("WO-")
    assert wo["status"] == "COMPLETED"
    assert wo["post_snapshot"]["temp_de"] == 45.2

    wo_list = client.get("/api/work-orders?device_id=PUMP-SHIFT-01", headers=auth_headers).json()
    assert any(item["work_order_id"] == wo["work_order_id"] for item in wo_list)


def test_submit_diagnose_followup_and_step_toggle_archive_loop(
    client: TestClient,
    runtime_dir: Path,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(original_query=q, sub_questions=[SubQuestion(question="轴承", intent="检索")]),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda *args, **kw: MultiRetrievalResult(
            reranked=True,
            documents=[
                Document(
                    page_content="驱动端轴承超温超振应立即停机执行 LOTO 并冷却至 50℃ 以下拆检。",
                    metadata={
                        "doc_id": "guide",
                        "chunk_id": "c03",
                        "source": "industrial_centrifugal_pump_guide.md",
                        "section_path": "轴承干磨",
                        "retrieval_score": 0.91,
                        "rerank_score": 0.98,
                    },
                )
            ],
        ),
    )
    monkeypatch.setattr(
        data_nodes,
        "_summarize_impl",
        lambda private: data_nodes._data_update(
            private,
            descriptions=[DataDescription(kind="THRESHOLD", description="轴承温度与振动突破红线。")],
            semantic_status="OK",
        ),
    )

    def stub_structured(schema, prompt_name, payload):
        if schema is nodes.TextExtraction:
            t = payload["text"]
            return schema(summary=t, observations=[t])
        if schema is nodes.ManualSynthesis:
            return schema(
                mechanism="干磨退化",
                actions=[
                    RecommendedAction(
                        action="立即停机执行 LOTO",
                        priority="HIGH",
                        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="guide#c03"),
                    )
                ],
            )
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.BEARING_DEGRADATION,
                confidence=Confidence.HIGH,
                support_refs=[EvidenceRef(kind=EvidenceKind.THRESHOLD, id="BEARING_TEMP_DE_TRIP")],
                explanation="驱动端轴承干磨过热。",
            ),
            insufficient_evidence=False,
        )

    def stub_logic_turn(payload):
        return logic_chain.AssistantLogicTurnDraft(
            lead_in=f"针对提问「{payload['engineer_input']}」给出诊断逻辑：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="OBSERVATION",
                    claim="驱动端轴承温度及振动均已突破停机红线。",
                    bindings=[logic_chain.BindingTargetInput(source_id="flag:BEARING_TEMP_DE_TRIP", quote_span="BEARING_TEMP_DE_TRIP")],
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="停机断电并实施 LOTO 挂牌上锁",
                    parent_ids=["N1"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:guide#c03", quote_span="LOTO")],
                    step_id="step-1",
                    priority="HIGH",
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N3",
                    kind="ACTION",
                    claim="待冷却后检查轴承游隙及润滑油脂状态",
                    parent_ids=["N2"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:guide#c03", quote_span="冷却至 50℃ 以下")],
                    step_id="step-2",
                    priority="MEDIUM",
                ),
            ],
        )

    monkeypatch.setattr(nodes, "_structured", stub_structured)
    monkeypatch.setattr(nodes, "_invoke_logic_turn", stub_logic_turn)
    monkeypatch.setattr(
        nodes,
        "_review_structured",
        lambda *args: nodes.RuleReviewDraft(has_conflict=False, review_notes=["未发现与硬性规则冲突。"]),
    )

    # 通过生产网关推入 09:30–10:20 数据，验证主图直接从 scada_telemetry 查询排障
    _seed_live_frames(client, auth_headers, "2026-09-15T09:30:00", 601)
    payload = {
        "client_id": "cid-idempotent-lan-003",
        "device_id": "PUMP-IS100-80-160-01",
        "start_time": "2026-09-15T09:30:00",
        "end_time": "2026-09-15T10:20:00",
        "alarm_code": "TAHH-101;VAHH-102",
        "user_query": "驱动端轴承急剧升温伴振动破红线跳机",
    }
    first = client.post("/api/diagnose", json=payload, headers=auth_headers)
    assert first.status_code == 202
    trace_id = first.json()["trace_id"]

    second = client.post("/api/diagnose", json=payload, headers=auth_headers)
    assert second.status_code == 202
    assert second.json()["trace_id"] == trace_id

    deadline = time.monotonic() + 20.0
    final_detail = None
    while time.monotonic() < deadline:
        detail = client.get(f"/api/archives/{trace_id}", headers=auth_headers).json()
        if detail["summary"]["status"] in ("COMPLETED", "FAILED"):
            final_detail = detail
            break
        time.sleep(0.2)

    assert final_detail is not None
    assert final_detail["summary"]["status"] == "COMPLETED", final_detail["summary"]["error"]
    assert final_detail["summary"]["alert_severity"] == "DANGER"
    assert final_detail["summary"]["popup_required"] is True
    assert final_detail["summary"]["turn_count"] == 1
    assert final_detail["summary"]["logic_nodes_count"] == 3
    assert "markdown" not in final_detail
    assert (runtime_dir / "archives" / f"{trace_id}.json").is_file()
    assert not (runtime_dir / "archives" / f"{trace_id}.md").exists()

    # 1. 勾选第 1 步维修动作
    step_res = client.post(
        f"/api/archives/{trace_id}/steps",
        json={"completed_step_ids": ["step-1"]},
        headers=auth_headers,
    )
    assert step_res.status_code == 200
    assert step_res.json()["summary"]["steps_done"] == 1

    # 2. 发起第 2 轮同存档纯文字追问（保持第 1 步完成态，不重置数据）
    turn_res = client.post(
        f"/api/archives/{trace_id}/turns",
        json={
            "client_id": "turn-2-client-01",
            "message": "已完成断电 LOTO，现在拆开轴承端盖要测哪些间隙？",
            "checked_step_ids": ["step-1"],
        },
        headers=auth_headers,
    )
    assert turn_res.status_code == 202

    deadline = time.monotonic() + 20.0
    turn2_detail = None
    while time.monotonic() < deadline:
        detail = client.get(f"/api/archives/{trace_id}", headers=auth_headers).json()
        if detail["summary"]["status"] in ("COMPLETED", "FAILED") and detail["summary"]["turn_count"] >= 2:
            turn2_detail = detail
            break
        time.sleep(0.2)

    assert turn2_detail is not None
    assert turn2_detail["summary"]["turn_count"] == 2
    assert turn2_detail["summary"]["steps_done"] == 1
    assert "间隙" in turn2_detail["state"]["session"]["turns"][1]["engineer_input"]

    # 3. 确认已移除工单结案接口
    status_endpoint = client.post(
        f"/api/archives/{trace_id}/status",
        json={"status": "RESOLVED"},
        headers=auth_headers,
    )
    assert status_endpoint.status_code in (404, 405)

    # 4. 校验实时诊断读取实库（telemetry_uri == ""）与终点时刻+回溯时长模式提交、纯问答（lookback_minutes=0）
    lb_sub = client.post(
        "/api/diagnose",
        json={
            "client_id": "cid-lookback-30m-01",
            "device_id": "PUMP-IS100-80-160-01",
            "end_time": "10:10:00",
            "lookback_minutes": 40,
            "user_query": "回溯 40 分钟核查轴承跳机过程",
        },
        headers=auth_headers,
    )
    assert lb_sub.status_code == 202
    assert lb_sub.json()["start_time"] == "2026-09-15T09:30:00"
    assert lb_sub.json()["end_time"] == "2026-09-15T10:10:00"
    lb_detail = client.get(f"/api/archives/{lb_sub.json()['trace_id']}", headers=auth_headers).json()
    assert lb_detail["state"]["context"]["telemetry_uri"] == ""

    qa_sub = client.post(
        "/api/diagnose",
        json={
            "client_id": "cid-lookback-qa-00",
            "device_id": "PUMP-IS100-80-160-01",
            "end_time": "",
            "lookback_minutes": 0,
            "user_query": "如何测量离心泵轴承轴向游隙？",
        },
        headers=auth_headers,
    )
    assert qa_sub.status_code == 202
    assert qa_sub.json()["start_time"] == ""
    assert qa_sub.json()["end_time"] == ""

    # 5. 校验 DeepSeek 移动版文件上传（CSV/TXT 附件）与无绑定设备纯问答归档记录
    attach_sub = client.post(
        "/api/diagnose",
        json={
            "client_id": "cid-mobile-attach-01",
            "device_id": "",
            "user_query": "帮我解读巡检导出的 CSV 振动样本",
            "lookback_minutes": 0,
            "attachments": [
                {
                    "name": "bearing_log.csv",
                    "mime_type": "text/csv",
                    "content_text": "ts,vib_de,temp_de\n2026-11-25T10:00:00,4.9,76.5\n",
                    "size_bytes": 54,
                }
            ],
        },
        headers=auth_headers,
    )
    assert attach_sub.status_code == 202
    attach_tid = attach_sub.json()["trace_id"]
    assert attach_sub.json()["device_id"] == "GENERAL-QA"

    # 等待最后提交的任务在退出夹具前收尾，避免清理句柄冲突
    for tid in (lb_sub.json()["trace_id"], qa_sub.json()["trace_id"], attach_tid):
        end_wait = time.monotonic() + 10.0
        while time.monotonic() < end_wait:
            st = client.get(f"/api/archives/{tid}", headers=auth_headers).json()["summary"]["status"]
            if st in ("COMPLETED", "FAILED"):
                break
            time.sleep(0.05)

    att_detail = client.get(f"/api/archives/{attach_tid}", headers=auth_headers).json()
    assert "[附件 bearing_log.csv (54 B)]" in att_detail["state"]["context"]["user_query"]
    assert "4.9,76.5" in att_detail["state"]["context"]["user_query"]


def test_vision_summary_propagation_image_serving_and_archive_sse_stream(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64
    import io
    from PIL import Image
    from src.schemas.state import VisionState

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(180, 70, 50)).save(buf, format="JPEG")
    data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(original_query=q, sub_questions=[SubQuestion(question="图像", intent="核查")]),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda *args, **kw: MultiRetrievalResult(reranked=True, documents=[]),
    )

    def stub_vision_node(state):
        return {
            "vision": VisionState(
                status="NO_DEFECT",
                findings=[],
                summary="[图1] upload.jpg\n画面为一幅红色测试样本图，非现场泵体照片。",
            )
        }

    def stub_structured(schema, prompt_name, payload):
        if schema is nodes.TextExtraction:
            t = payload["text"]
            return schema(summary=t, observations=[t])
        if schema is nodes.ManualSynthesis:
            return schema(mechanism="已收到图像，需补充现场泵位号。")
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                confidence=Confidence.HIGH,
                support_refs=[EvidenceRef(kind=EvidenceKind.VISION, id="img-1")],
                explanation="收到图片，确认非离心泵现场照。",
            ),
            insufficient_evidence=True,
        )

    captured_payload: dict = {}

    def stub_logic_turn(payload):
        captured_payload.update(payload)
        return logic_chain.AssistantLogicTurnDraft(
            lead_in="已收到您上传的现场图片，识别结果为非泵体测试图。",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="OBSERVATION",
                    claim="上传图片画面为纯色测试图，未见离心泵本体。",
                    bindings=[logic_chain.BindingTargetInput(source_id="vision:img-1", quote_span="红色测试样本图")],
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="请对准泵体或铭牌重新拍摄上传。",
                    parent_ids=["N1"],
                    step_id="step-1",
                    priority="MEDIUM",
                ),
            ],
        )

    monkeypatch.setattr("src.sub_agents.vision_agent.vision_nodes.vision_node", stub_vision_node)
    monkeypatch.setattr(nodes, "_structured", stub_structured)
    monkeypatch.setattr(nodes, "_invoke_logic_turn", stub_logic_turn)
    monkeypatch.setattr(
        nodes,
        "_review_structured",
        lambda *args: nodes.RuleReviewDraft(has_conflict=False, review_notes=["合规"]),
    )

    sub = client.post(
        "/api/diagnose",
        json={
            "client_id": "cid-vision-img-sse-01",
            "device_id": "",
            "user_query": "这是什么情况",
            "lookback_minutes": 0,
            "images": [{"name": "sample.jpg", "data_url": data_url}],
        },
        headers=auth_headers,
    )
    assert sub.status_code == 202
    trace_id = sub.json()["trace_id"]

    # 图片回传接口必须鉴权且返回 JPEG
    assert client.get(f"/api/archives/{trace_id}/images/img-1").status_code == 401
    img_res = client.get(f"/api/archives/{trace_id}/images/img-1", headers=auth_headers)
    assert img_res.status_code == 200
    assert img_res.headers.get("content-type", "").startswith("image/jpeg")

    # SSE 流必须依次推送 stage / delta / done
    with client.stream("GET", f"/api/archives/{trace_id}/stream", headers=auth_headers) as stream_resp:
        assert stream_resp.status_code == 200
        assert stream_resp.headers.get("content-type", "").startswith("text/event-stream")
        body_text = "".join(stream_resp.iter_text())

    assert "event: stage" in body_text
    assert "event: delta" in body_text
    assert "event: done" in body_text

    # 等待归档收尾，校验 vision 透传与图片列表
    detail = client.get(f"/api/archives/{trace_id}", headers=auth_headers).json()
    assert detail["summary"]["status"] == "COMPLETED"
    assert detail["images"][0]["url"] == f"/api/archives/{trace_id}/images/img-1"
    assert detail["process_steps"]
    reasoner_step = next(s for s in detail["process_steps"] if s["node"] == "reasoner")
    assert reasoner_step["status"] == "skipped" and reasoner_step["detail"] == "短链跳过"
    assert captured_payload["reasoning"]["skipped"] is True
    assert captured_payload["vision"]["image_count"] == 1
    assert any(item["source_id"] == "vision:img-1" for item in captured_payload["upstream_catalog"])


def test_fatal_api_402_aborts_and_preserves_clean_history(
    client: TestClient,
    runtime_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """验证上游 API 402 余额不足时：立即熔断、SSE 推送 error、不污染新列表且不破坏已有归档。"""
    import base64
    import io
    import httpx
    import openai
    from PIL import Image

    from src.schemas.state import VisionState

    auth_headers = {"X-PHM-Key": TEST_LAN_KEY}

    def raise_402(*args, **kwargs):
        req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        resp = httpx.Response(402, request=req)
        raise openai.APIStatusError(
            "Error code: 402 - {'error': {'message': 'Insufficient Balance'}}",
            response=resp,
            body={"error": {"message": "Insufficient Balance"}},
        )

    monkeypatch.setattr(manual_agent, "rewrite_query", raise_402)
    assist_calls = 0

    def should_not_run(*args, **kwargs):
        nonlocal assist_calls
        assist_calls += 1
        raise AssertionError("402 熔断后不应继续进入后续节点")

    monkeypatch.setattr(nodes, "_invoke_logic_turn", should_not_run)

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(180, 70, 50)).save(buf, format="JPEG")
    data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    # Stub vision so only manual hits 402
    monkeypatch.setattr(
        "src.sub_agents.vision_agent.vision_nodes.vision_node",
        lambda state: {"vision": VisionState(status="NO_DEFECT", findings=[], summary="测试图")},
    )

    sub = client.post(
        "/api/diagnose",
        json={
            "client_id": "cid-fatal-new-01",
            "device_id": "",
            "user_query": "轴承温升如何检查",
            "lookback_minutes": 0,
            "images": [{"name": "p.jpg", "data_url": data_url}],
        },
        headers=auth_headers,
    )
    assert sub.status_code == 202
    fail_tid = sub.json()["trace_id"]

    with client.stream("GET", f"/api/archives/{fail_tid}/stream", headers=auth_headers) as stream_resp:
        sse_body = "".join(stream_resp.iter_text())

    assert "event: error" in sse_body
    assert "余额不足" in sse_body
    assert "API_INSUFFICIENT_BALANCE" in sse_body
    assert assist_calls == 0

    # 新会话失败不应污染归档列表，且失败上传的图片文件已清理
    archives_list = client.get("/api/archives", headers=auth_headers).json()
    assert not any(a["trace_id"] == fail_tid for a in archives_list)
    assert list((runtime_dir / "uploads").glob(f"{fail_tid}*")) == []

    # 同 client_id 重新提交不会卡在失效旧任务上；先做一轮正常会话再模拟追问 402
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult

    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(original_query=q, sub_questions=[SubQuestion(question=q, intent="检索")]),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *a, **kw: MultiRetrievalResult(reranked=True, documents=[]))
    monkeypatch.setattr(
        nodes,
        "_invoke_logic_turn",
        lambda payload: logic_chain.AssistantLogicTurnDraft(
            lead_in="首轮正常答复：",
            nodes=[logic_chain.EmitLogicNodeTool(node_id="N1", kind="ACTION", claim="先检查润滑油位。")],
        ),
    )
    ok_sub = client.post(
        "/api/diagnose",
        json={"client_id": "cid-fatal-new-01", "device_id": "", "user_query": "检查步骤", "lookback_minutes": 0},
        headers=auth_headers,
    )
    assert ok_sub.status_code == 202
    ok_tid = ok_sub.json()["trace_id"]
    assert ok_tid != fail_tid
    with client.stream("GET", f"/api/archives/{ok_tid}/stream", headers=auth_headers) as s_ok:
        assert "event: done" in "".join(s_ok.iter_text())

    # 追问时触发 402：SSE 报 error，且原归档第 1 轮数据完整不受破坏
    monkeypatch.setattr(manual_agent, "rewrite_query", raise_402)
    f_sub = client.post(
        f"/api/archives/{ok_tid}/turns",
        json={"client_id": "cid-fatal-turn-2", "message": "继续排查"},
        headers=auth_headers,
    )
    assert f_sub.status_code == 202
    with client.stream("GET", f"/api/archives/{ok_tid}/stream", headers=auth_headers) as s_err:
        err_body = "".join(s_err.iter_text())
    assert "event: error" in err_body
    assert "余额不足" in err_body

    # 列表与详情中仍保留第 1 轮完整记录
    summary_after = client.get("/api/archives", headers=auth_headers).json()
    ok_item = next(a for a in summary_after if a["trace_id"] == ok_tid)
    assert ok_item["status"] == "COMPLETED"
    assert ok_item["turn_count"] == 1
    detail_after = client.get(f"/api/archives/{ok_tid}", headers=auth_headers).json()
    assert len(detail_after["state"]["session"]["turns"]) == 1
