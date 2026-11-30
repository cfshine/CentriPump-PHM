"""验证从原始 CSV 到智能助理主图、硬性安全提醒、独立规则复审与报告落盘的完整契约。"""

from pathlib import Path

from langchain_core.documents import Document
import pytest

from scripts.run_demo import create_case
from src.orchestrator import logic_chain, nodes
from src.orchestrator.runner import run_diagnosis
from src.schemas.state import (
    AlertSeverity,
    Confidence,
    DataDescription,
    DiagnosisState,
    EvidenceKind,
    EvidenceRef,
    FailureMode,
    FailureModeProposal,
    RecommendedAction,
    create_initial_state,
)
from src.sub_agents.data_agent import data_nodes
from src.sub_agents.data_agent.data_tools import query_scada_telemetry
from src.sub_agents.manual_agent import manual_agent, run_manual_pipeline
from src.sub_agents.manual_agent.manual_llm import SubQuestion
from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
from src.sub_agents.manual_agent.retriever import MultiRetrievalResult


def case_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DiagnosisState:
    import scripts.run_demo as demo

    (tmp_path / "data/sample_inputs").mkdir(parents=True)
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    csv_path = create_case()
    return create_initial_state(
        trace_id=f"demo-test-{tmp_path.name}",
        device_id="PUMP-DEMO-BEARING-01",
        start_time="2026-11-17T00:00:00",
        end_time="2026-11-17T00:30:00",
        user_query="驱动端轴承温振持续升高。",
        telemetry_uri=str(csv_path),
    )


def _mock_assistant_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(
            original_query=q,
            sub_questions=[SubQuestion(question="驱动端轴承温振异常", intent="规程检索")],
        ),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda queries, **kw: MultiRetrievalResult(
            reranked=True,
            documents=[
                Document(
                    page_content="驱动端轴承温度达到80℃或振动达到4.5mm/s触发停机线，应立即隔离冷却。",
                    metadata={
                        "doc_id": "DEMO-BEARING-MANUAL",
                        "chunk_id": "bearing-01",
                        "source": "demo_bearing_manual.md",
                        "section_path": "轴承温振异常",
                        "retrieval_score": 0.88,
                        "rerank_score": 0.96,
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
            descriptions=[
                DataDescription(
                    kind="THRESHOLD",
                    description="驱动端轴承温度与振动突破国标停机红线。",
                    evidence=["BEARING_TEMP_DE_TRIP", "VIB_DE_TRIP"],
                )
            ],
            semantic_status="OK",
        ),
    )

    def fake_structured(schema, prompt_name, payload):
        if schema is nodes.TextExtraction:
            text = payload["text"]
            return schema(summary=text, observations=[text])
        if schema is nodes.ManualSynthesis:
            return schema(
                mechanism="驱动端轴承润滑失效或滚道剥落",
                actions=[
                    RecommendedAction(
                        action="隔离断电后检查润滑及游隙",
                        priority="HIGH",
                        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="DEMO-BEARING-MANUAL#bearing-01"),
                    )
                ],
            )
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.BEARING_DEGRADATION,
                confidence=Confidence.HIGH,
                support_refs=[
                    EvidenceRef(kind=EvidenceKind.THRESHOLD, id="BEARING_TEMP_DE_TRIP"),
                    EvidenceRef(kind=EvidenceKind.MANUAL, id="DEMO-BEARING-MANUAL#bearing-01"),
                ],
                explanation="驱动端温度与振动同步越过停机线，符合轴承干磨退化特征。",
            ),
            insufficient_evidence=False,
        )

    def fake_logic_turn(payload):
        return logic_chain.AssistantLogicTurnDraft(
            lead_in="轴承温振突破停机线，仅供参考：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="OBSERVATION",
                    claim="驱动端轴承最高温度达到85.5℃，最高振动5.25 mm/s。",
                    bindings=[logic_chain.BindingTargetInput(source_id="metric:overall:max_temp_de", quote_span="85.5")],
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="立即停机断电挂牌并等待轴承箱自然冷却",
                    parent_ids=["N1"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:DEMO-BEARING-MANUAL#bearing-01", quote_span="立即隔离冷却")],
                    step_id="step-1",
                    priority="HIGH",
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N3",
                    kind="ACTION",
                    claim="冷却至50℃以下后盘车并取样检查润滑脂污染状态",
                    parent_ids=["N2"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:DEMO-BEARING-MANUAL#bearing-01", quote_span="80℃")],
                    step_id="step-2",
                    priority="MEDIUM",
                ),
            ],
        )

    monkeypatch.setattr(nodes, "_structured", fake_structured)
    monkeypatch.setattr(nodes, "_invoke_logic_turn", fake_logic_turn)
    monkeypatch.setattr(
        nodes,
        "_review_structured",
        lambda *args: nodes.RuleReviewDraft(has_conflict=False, review_notes=["未发现规则冲突。"]),
    )


def test_raw_csv_to_json_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_assistant_models(monkeypatch)
    state = case_state(tmp_path, monkeypatch)
    archive_path = tmp_path / "archive.json"
    final = DiagnosisState.model_validate(run_diagnosis(state, archive_path=str(archive_path)))
    assert final.data.quality.status == "OK"
    assert final.data.quality.total_points == 361
    metrics = {m.name: m.value for m in final.data.measurements if m.segment == "overall"}
    assert metrics["max_temp_de"] == 85.5
    assert metrics["max_vib_de"] == 5.25
    assert [e.chunk_id for e in final.manual.evidences] == ["bearing-01"]
    assert final.manual.generation_status == "SKIPPED"
    assert final.alert.severity == AlertSeverity.DANGER
    assert final.alert.popup_required is True
    assert final.reasoning.failure_mode == FailureMode.BEARING_DEGRADATION
    assert final.session.turn_count == 1
    assert len(final.session.turns[0].logic_chain) == 3
    assert len(final.session.repair_steps) == 2
    assert final.session.turns[0].rule_review.status == "ALIGNED"
    assert final.vision.status == "NO_IMAGE"
    assert archive_path.is_file()
    assert not archive_path.with_suffix(".md").exists()
    saved = DiagnosisState.model_validate_json(archive_path.read_text(encoding="utf-8"))
    assert saved.alert == final.alert
    assert saved.session == final.session


def test_missing_csv_does_not_block_assistant_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_assistant_models(monkeypatch)
    state = case_state(tmp_path, monkeypatch)
    Path(state.context.telemetry_uri).unlink()

    def missing_data_structured(schema, prompt_name, payload):
        if schema is nodes.TextExtraction:
            text = payload["text"]
            return schema(summary=text, observations=[text])
        if schema is nodes.ManualSynthesis:
            return schema(mechanism="轴承异常排查", actions=[])
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                confidence=Confidence.LOW,
                support_refs=[],
                explanation="时序数据源读取失败，缺少测量证据。",
            ),
            insufficient_evidence=True,
        )

    monkeypatch.setattr(nodes, "_structured", missing_data_structured)
    monkeypatch.setattr(
        nodes,
        "_invoke_logic_turn",
        lambda payload: logic_chain.AssistantLogicTurnDraft(
            lead_in="当前缺失 SCADA 采样数据，仅供参考：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="ACTION",
                    claim="请按指南先做现场红外复测轴承温升并核查油脂状况。",
                    step_id="step-1",
                )
            ],
        ),
    )
    final = DiagnosisState.model_validate(run_diagnosis(state))
    assert final.data.quality.status == "FAILED"
    assert final.manual.status == "HIT"
    assert final.reasoning.proposal is None
    assert final.session.turn_count == 1
    assert "复测" in final.session.turns[0].assistant_reply


def test_csv_filters_device_and_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = case_state(tmp_path, monkeypatch)
    records = query_scada_telemetry(
        state.context.device_id,
        "2026-11-17T00:10:00",
        "2026-11-17T00:10:10",
        csv_path=state.context.telemetry_uri,
    )
    assert len(records) == 3
    assert not query_scada_telemetry(
        "OTHER-DEVICE",
        state.context.start_time,
        state.context.end_time,
        csv_path=state.context.telemetry_uri,
    )


def test_csv_rejects_invalid_measurements(tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text("timestamp,device_id\n2026-11-17T00:00:00,P\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV 缺少字段"):
        query_scada_telemetry("P", "2026-11-17T00:00:00", "2026-11-17T00:30:00", csv_path=str(path))


def test_manual_no_hit_does_not_invent_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = case_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(original_query=q, sub_questions=[SubQuestion(question=q, intent="检索")]),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: MultiRetrievalResult())
    out = run_manual_pipeline(state)
    assert out.status == "NO_HIT"
    assert not out.evidences
