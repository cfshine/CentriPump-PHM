"""验证从原始 CSV 到裁决/报告的连接，以及失败路径不会被自动放行。"""

from pathlib import Path

import pytest

from scripts.run_demo import create_case
from src.orchestrator.runner import run_diagnosis
from src.schemas.state import DiagnosisState, create_initial_state
from src.sub_agents.data_agent.data_tools import query_scada_telemetry


def case_state(tmp_path, monkeypatch):
    import scripts.run_demo as demo
    (tmp_path / "data/sample_inputs").mkdir(parents=True)
    (tmp_path / "data/manuals").mkdir()
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    csv_path, manual_path = create_case()
    state = create_initial_state(
        trace_id=f"demo-test-{tmp_path.name}", device_id="PUMP-DEMO-BEARING-01",
        start_time="2026-11-17T00:00:00", end_time="2026-11-17T00:30:00",
        user_query="驱动端轴承温振持续升高。",
    )
    state.context.analysis_mode = "offline"
    state.context.manual_backend = "keyword"
    state.context.telemetry_uri = str(csv_path)
    state.context.manual_uri = str(manual_path)
    return state


def test_raw_csv_to_report(tmp_path, monkeypatch):
    state = case_state(tmp_path, monkeypatch)
    report_path = tmp_path / "report.md"
    final = DiagnosisState.model_validate(run_diagnosis(state, report_path=str(report_path)))
    assert final.data.quality.status == "OK"
    assert final.data.quality.total_points == 361
    metrics = {m.name: m.value for m in final.data.measurements if m.segment == "overall"}
    assert metrics["max_temp_de"] == 85.5
    assert metrics["max_vib_de"] == 5.25
    assert [e.chunk_id for e in final.manual.evidences] == ["bearing-01"]
    assert final.safety.decision == "BLOCK"
    assert final.safety.failure_mode == "BEARING_DEGRADATION"
    assert final.vision.status == "NO_IMAGE"
    report = report_path.read_text(encoding="utf-8")
    assert "未调用语言模型" in report
    assert "DEMO-BEARING-MANUAL" in report
    saved = DiagnosisState.model_validate_json(report_path.with_suffix(".json").read_text(encoding="utf-8"))
    assert saved.safety == final.safety


def test_missing_csv_is_failed_and_not_passed(tmp_path, monkeypatch):
    state = case_state(tmp_path, monkeypatch)
    Path(state.context.telemetry_uri).unlink()
    final = DiagnosisState.model_validate(run_diagnosis(state))
    assert final.data.quality.status == "FAILED"
    assert final.safety.decision == "INSUFFICIENT_DATA"
    assert "RULE_EVIDENCE_FAILURE_GUARD" in final.safety.rule_hits


def test_csv_filters_device_and_window(tmp_path, monkeypatch):
    state = case_state(tmp_path, monkeypatch)
    records = query_scada_telemetry(state.context.device_id,
        "2026-11-17T00:10:00", "2026-11-17T00:10:10", csv_path=state.context.telemetry_uri)
    assert len(records) == 3
    assert not query_scada_telemetry("OTHER-DEVICE", state.context.start_time,
                                   state.context.end_time, csv_path=state.context.telemetry_uri)


def test_csv_rejects_invalid_measurements(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("timestamp,device_id\n2026-11-17T00:00:00,P\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV 缺少字段"):
        query_scada_telemetry("P", "2026-11-17T00:00:00", "2026-11-17T00:30:00", csv_path=str(path))


def test_manual_no_hit_does_not_invent_evidence(tmp_path, monkeypatch):
    from src.sub_agents.manual_agent import retrieve_local_manual
    state = case_state(tmp_path, monkeypatch)
    state.engineer_text.text = "无相关描述"
    assert retrieve_local_manual(state).status == "NO_HIT"
    assert not retrieve_local_manual(state).evidences
