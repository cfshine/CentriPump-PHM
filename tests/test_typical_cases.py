"""验证全天 24 小时 SCADA 数据集、7 万字离心泵维修指南及 6 个典型案例在 Schema 4.0 主图下的端到端契约。"""

from __future__ import annotations

from pathlib import Path
import re
from uuid import uuid4

from langchain_core.documents import Document
import numpy as np
import pandas as pd
import pytest

from src.orchestrator import logic_chain, nodes
from src.orchestrator.runner import run_diagnosis
from src.schemas.state import (
    Confidence,
    DataDescription,
    DiagnosisState,
    EvidenceKind,
    EvidenceRef,
    FailureMode,
    FailureModeProposal,
    RecommendedAction,
)
from src.sub_agents.data_agent import data_nodes
from src.sub_agents.manual_agent import manual_agent
from src.sub_agents.manual_agent.doc_process import (
    clean_documents,
    load_documents,
    split_documents,
    structure_documents,
)
from src.sub_agents.manual_agent.manual_llm import SubQuestion
from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
from src.sub_agents.manual_agent.retriever import MultiRetrievalResult

ROOT = Path(__file__).resolve().parents[1]
GUIDE_PATH = ROOT / "data" / "manuals" / "industrial_centrifugal_pump_guide.md"
FULL_DAY_CSV = ROOT / "data" / "sample_inputs" / "full_day_2026-09-15_scada.csv"
CASES_DIR = ROOT / "data" / "sample_inputs" / "cases"


def test_industrial_pump_guide_word_count_and_chunking():
    assert GUIDE_PATH.is_file(), f"缺少指南文件：{GUIDE_PATH}"
    text = GUIDE_PATH.read_text(encoding="utf-8")
    hanzi_count = len(re.findall(r"[\u4e00-\u9fff]", text))
    assert hanzi_count >= 50000, f"纯中文汉字数不足 50000：{hanzi_count}"

    docs = load_documents(GUIDE_PATH)
    cleaned = clean_documents(docs)
    records = structure_documents(cleaned)
    chunks = split_documents(records)

    assert len(records) >= 50
    assert len(chunks) >= 120
    assert "零基础" in records[0].section_path[0] or "离心泵" in records[0].section_path[0]
    assert all(chunk.section_path for chunk in chunks)
    assert all(chunk.doc_id and chunk.chunk_id for chunk in chunks)


def test_full_day_scada_dataset_integrity():
    assert FULL_DAY_CSV.is_file(), f"缺少全天数据集：{FULL_DAY_CSV}"
    df = pd.read_csv(FULL_DAY_CSV, keep_default_na=False)
    expected_cols = {
        "timestamp", "device_id", "flow_rate", "press_out", "press_in",
        "temp_de", "temp_nde", "vib_rms_de", "vib_rms_nde",
        "motor_current", "operating_state", "alarm_code",
    }
    assert set(df.columns) == expected_cols
    assert len(df) == 17280

    ts = pd.to_datetime(df["timestamp"], errors="raise")
    assert ts.iloc[0].isoformat() == "2026-09-15T00:00:00"
    assert ts.iloc[-1].isoformat() == "2026-09-15T23:59:55"
    assert (ts.diff().dropna().dt.total_seconds() == 5).all()

    numeric_cols = [
        "flow_rate", "press_out", "press_in", "temp_de", "temp_nde",
        "vib_rms_de", "vib_rms_nde", "motor_current",
    ]
    assert np.isfinite(df[numeric_cols].to_numpy(dtype=float)).all()
    assert (df.loc[df["operating_state"] == "NORMAL", "alarm_code"] == "NONE").all()
    assert (df.loc[df["operating_state"] == "TRIP_SHUTDOWN", "alarm_code"] == "NONE").all()


CASE_EXPECTATIONS = [
    ("case_01_normal_baseline.json", "NONE", False, "NORMAL", set()),
    ("case_02_suction_clog_cavitation.json", "NOTICE", False, "CAVITATION", {"PRESS_IN_LOW", "CV_UNSTABLE"}),
    ("case_03_bearing_dry_trip.json", "DANGER", True, "BEARING_DEGRADATION", {"BEARING_TEMP_DE_TRIP", "VIB_DE_TRIP"}),
    ("case_04_impeller_rub_overload.json", "DANGER", True, "MOTOR_OVERLOAD", {"CURRENT_HIGH"}),
    ("case_05_seal_leak_hydraulic_drift.json", "NOTICE", False, "HYDRAULIC_IMBALANCE", {"FLOW_DEV", "PRESS_OUT_DEV"}),
    ("case_06_sensor_dropout_insufficient.json", "NONE", False, "INSUFFICIENT_EVIDENCE", set()),
]


def _pick_real_guide_chunk(query: str) -> Document:
    chunks = split_documents(structure_documents(clean_documents(load_documents(GUIDE_PATH))))
    keywords = ("正常", "汽蚀", "轴承", "过载", "密封", "断连", "复勘", "检查", "应")
    scored = []
    for chunk in chunks:
        score = sum(1 for kw in keywords if kw in query and kw in chunk.text)
        scored.append((score, chunk))
    scored.sort(key=lambda item: -item[0])
    chosen = scored[0][1]
    return Document(
        page_content=chosen.text,
        metadata={
            "doc_id": chosen.doc_id,
            "chunk_id": chosen.chunk_id,
            "source": str(GUIDE_PATH),
            "section_path": " > ".join(chosen.section_path),
            "retrieval_score": 0.88,
            "rerank_score": 0.92,
        },
    )


@pytest.mark.parametrize(
    "filename, expected_severity, expected_popup, expected_mode, expected_hits",
    CASE_EXPECTATIONS,
)
def test_typical_cases_contracts_and_end_to_end_alerts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    expected_severity: str,
    expected_popup: bool,
    expected_mode: str,
    expected_hits: set[str],
):
    case_file = CASES_DIR / filename
    state = DiagnosisState.model_validate_json(case_file.read_text(encoding="utf-8"))
    state = state.model_copy(
        update={"context": state.context.model_copy(update={"trace_id": f"{case_file.stem}-{uuid4().hex[:8]}"})}
    )

    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(original_query=q, sub_questions=[SubQuestion(question=q[:60], intent="检索")]),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda queries, **kwargs: MultiRetrievalResult(
            reranked=True,
            documents=[_pick_real_guide_chunk(" ".join(queries))],
        ),
    )
    monkeypatch.setattr(
        data_nodes,
        "_summarize_impl",
        lambda private: (
            {}
            if private.data.quality.status == "EMPTY"
            else data_nodes._data_update(
                private,
                descriptions=[DataDescription(kind="TREND", description="窗口数据特征已提炼。")],
                semantic_status="OK",
            )
        ),
    )

    def stub_structured(schema, prompt_name, payload):
        if schema is nodes.TextExtraction:
            t = payload["text"]
            return schema(summary=t, observations=[t])
        if schema is nodes.ManualSynthesis:
            doc = payload["documents"][0]
            ref_id = f"{doc['doc_id']}#{doc['chunk_id']}"
            return schema(
                mechanism="规程机理摘要",
                actions=[
                    RecommendedAction(
                        action="按指南规程核查现场状态并确认安全措施",
                        priority="MEDIUM",
                        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id=ref_id),
                    )
                ],
            )
        allowed = payload["allowed_refs"]
        meas_refs = [r for r in allowed if r["kind"] in ("THRESHOLD", "MEASUREMENT")]
        if not meas_refs:
            return nodes.ReasoningDraft(
                proposal=FailureModeProposal(
                    failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                    confidence=Confidence.LOW,
                    support_refs=[],
                    explanation="缺少测量与图片客观依据。",
                ),
                insufficient_evidence=True,
            )
        first_ref = EvidenceRef.model_validate(meas_refs[0])
        mode_enum = FailureMode(expected_mode)
        conf = Confidence.HIGH if expected_severity == "NONE" else Confidence.MEDIUM
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=mode_enum,
                confidence=conf,
                support_refs=[first_ref],
                explanation=f"智能助理归因候选：{expected_mode}",
            ),
            insufficient_evidence=False,
        )

    def fake_logic_turn(payload):
        cat = payload.get("upstream_catalog") or []
        first_sid = cat[0]["source_id"] if cat else ""
        return logic_chain.AssistantLogicTurnDraft(
            lead_in=f"【仅供参考】针对 {expected_mode} 的现场核查答复：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="OBSERVATION",
                    claim="已结合本轮现场输入与检索规程核查记录。",
                    bindings=[logic_chain.BindingTargetInput(source_id=first_sid, quote_span="")] if first_sid else [],
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="核对现场仪表与安全隔离前提后逐步确认。",
                    parent_ids=["N1"],
                    step_id="step-1",
                    priority="HIGH",
                ),
            ],
        )

    monkeypatch.setattr(nodes, "_structured", stub_structured)
    monkeypatch.setattr(nodes, "_invoke_logic_turn", fake_logic_turn)
    monkeypatch.setattr(
        nodes,
        "_review_structured",
        lambda *args: nodes.RuleReviewDraft(has_conflict=False, review_notes=["未发现与硬性规则冲突。"]),
    )

    archive_path = tmp_path / f"{case_file.stem}_archive.json"
    final = DiagnosisState.model_validate(run_diagnosis(state, archive_path=str(archive_path)))

    assert final.alert.severity.value == expected_severity
    assert final.alert.popup_required is expected_popup
    if filename.startswith("case_06_"):
        assert final.reasoning.proposal is None
    else:
        assert final.reasoning.failure_mode.value == expected_mode
    assert final.manual.status == "HIT"
    assert final.manual.generation_status == "SKIPPED"
    assert final.session.turn_count == 1
    assert final.session.turns[0].logic_chain
    assert final.session.turns[0].assistant_reply
    assert final.session.turns[0].rule_review.status == "ALIGNED"
    assert expected_hits.issubset(set(final.data.threshold_flags))
    assert archive_path.is_file()
    assert not (tmp_path / f"{case_file.stem}.md").exists()
