"""主图节点真实接口；在线模型用受控结构化输出替身，避免测试联网。"""
import pytest

from src.orchestrator import nodes
from src.schemas.state import (
    create_initial_state, DataState, DataQuality, Measurement, ManualState,
    FailureModeProposal, FailureMode, Confidence, EvidenceRef, EvidenceKind,
    SafetyState, SafetyVerdict, SafetyDecision, RiskLevel,
)


def state():
    return create_initial_state(trace_id="node-test", device_id="PUMP-TEST",
        start_time="2026-11-17T08:00:00+08:00", end_time="2026-11-17T08:30:00+08:00",
        user_query="轴承发热，请排查。")


def measured_state():
    s = state()
    s.data = DataState(quality=DataQuality(status="OK", total_points=361),
        measurements=[Measurement(name="max_temp_de", value=85, unit="℃")],
        threshold_flags=["BEARING_TEMP_DE_TRIP"])
    s.engineer_text = nodes.engineer_text_node(s.model_copy(update={
        "context": s.context.model_copy(update={"analysis_mode": "offline"})}))["engineer_text"]
    s.workflow = nodes.evidence_merge_node(s)["workflow"]
    return s


def test_start_normalizes_utc_and_rejects_reversed_window():
    s = state()
    assert nodes.start_node(s)["context"].start_time == "2026-11-17T00:00:00"
    s.context.end_time = "2026-11-16T00:00:00"
    with pytest.raises(ValueError, match="起点"):
        nodes.start_node(s)


def test_text_extraction_rejects_invented_observations(monkeypatch):
    monkeypatch.setattr(nodes, "_structured", lambda *args: nodes.TextExtraction(
        summary="现场异常", observations=["温度100℃"]))
    result = nodes.engineer_text_node(state())["engineer_text"]
    assert result.status == "FAILED"
    assert result.text == "轴承发热，请排查。"


def test_merge_materializes_actual_refs_and_degradation():
    s = measured_state()
    s.data.semantic_status = "FAILED"
    s.data.semantic_error = "timeout"
    workflow = nodes.evidence_merge_node(s)["workflow"]
    assert "data_summary" in workflow.degraded_steps
    assert any(ref.id == "max_temp_de" for ref in workflow.evidence_refs)
    assert any(ref.id == "BEARING_TEMP_DE_TRIP" for ref in workflow.evidence_refs)


@pytest.mark.parametrize("bad_ref", [True, False])
def test_reasoner_accepts_only_real_evidence(monkeypatch, bad_ref):
    s = measured_state()
    ref = EvidenceRef(kind=EvidenceKind.MEASUREMENT, id="imaginary" if bad_ref else "max_temp_de")
    monkeypatch.setattr(nodes, "_structured", lambda *args: nodes.ReasoningDraft(
        proposal=FailureModeProposal(failure_mode=FailureMode.BEARING_DEGRADATION,
            confidence=Confidence.MEDIUM, support_refs=[ref], explanation="温升支持轴承异常候选"),
        insufficient_evidence=False))
    result = nodes.reasoner_node(s)
    assert bool(result["reasoning"].error) == bad_ref
    if bad_ref:
        assert "reasoner" in result["workflow"].degraded_steps
    else:
        assert result["reasoning"].method == "llm"


def test_manual_failure_is_visible_to_gate(monkeypatch):
    import src.sub_agents.manual_agent as manual
    from rules.safety_guard import SafetyGuardEngine
    s = measured_state()
    s.data.threshold_flags = []
    s.data.measurements = [Measurement(name="max_temp_de", value=45, unit="℃")]
    monkeypatch.setattr(manual, "run_manual_pipeline", lambda s, **kwargs: ManualState(status="NO_HIT", error="空库"))
    out = nodes.manual_node(s)
    s.manual, s.workflow = out["manual"], out["workflow"]
    verdict = SafetyGuardEngine().evaluate(s)
    assert verdict.decision != "PASS"
    assert "RULE_MANUAL_EVIDENCE_GUARD" in verdict.rule_hits


def test_reporter_requires_verdict_and_hashes_protected_actions():
    s = measured_state()
    with pytest.raises(ValueError, match="裁决"):
        nodes.reporter_node(s)
    s.safety = SafetyState(verdict=SafetyVerdict(decision=SafetyDecision.BLOCK,
        risk_level=RiskLevel.CRITICAL, failure_mode=FailureMode.BEARING_DEGRADATION,
        rule_version="test", input_hash="input"))
    delivery = nodes.reporter_node(s)["delivery"]
    assert delivery.dispatch_type == "emergency_shutdown"
    assert delivery.summary
    assert any(r.id == "max_temp_de" for r in delivery.traceability)


def test_semantic_failure_preserves_measurements(monkeypatch):
    from src.sub_agents.data_agent import data_nodes
    s = measured_state()
    def fail(*args):
        raise TimeoutError("test timeout")
    monkeypatch.setattr(data_nodes, "_summarize_impl", fail)
    from src.schemas.state import DataAgentState, DataRequest
    private = DataAgentState(request=DataRequest(trace_id=s.context.trace_id, invocation_id="test-data",
        device_id=s.context.device_id, start_time=s.context.start_time, end_time=s.context.end_time), data=s.data)
    result = data_nodes.summarize_node(private)["data"]
    assert result.quality.status == "OK"
    assert result.measurements == s.data.measurements
    assert result.semantic_status == "FAILED"


def test_full_online_graph_contract_with_rag(tmp_path, monkeypatch):
    """真实图/CSV/State，模型和向量服务用可控结果验证各接口。"""
    import scripts.run_demo as demo
    from src.orchestrator.runner import run_diagnosis
    from src.schemas.state import DiagnosisState
    from src.sub_agents.manual_agent import manual_agent
    from src.sub_agents.manual_agent.manual_agent import AgentResult
    from src.sub_agents.manual_agent.retriever import MultiRetrievalResult
    from src.sub_agents.data_agent import data_nodes
    from langchain_core.documents import Document
    (tmp_path / "data/sample_inputs").mkdir(parents=True)
    (tmp_path / "data/manuals").mkdir()
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    csv_path, _ = demo.create_case()
    s = create_initial_state(trace_id="online-contract-" + tmp_path.name,
        device_id="PUMP-DEMO-BEARING-01", start_time="2026-11-17T00:00:00", end_time="2026-11-17T00:30:00",
        user_query="轴承发热，请排查。", telemetry_uri=str(csv_path))
    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: MultiRetrievalResult(reranked=True, documents=[Document(
            page_content="停机隔离后检查轴承。", metadata={"doc_id": "manual", "chunk_id": "bearing",
                "source": "manual.md", "retrieval_score": .8, "rerank_score": .9})]))
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    monkeypatch.setattr(manual_agent, "rewrite_query", lambda *args, **kwargs: QueryRewriteResult(
        original_query="轴承", sub_questions=[SubQuestion(question="轴承", intent="检索")]))
    monkeypatch.setattr(data_nodes, "_summarize_impl", lambda state: data_nodes._data_update(state, semantic_status="OK"))
    def model(schema, prompt, payload):
        if schema is nodes.TextExtraction:
            return schema(summary="轴承发热", observations=["轴承发热"])
        if schema is nodes.ManualSynthesis:
            return schema(mechanism="轴承异常候选", actions=[nodes.RecommendedAction(action="停机隔离后检查轴承",
                source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="manual#bearing"))])
        return nodes.ReasoningDraft(proposal=FailureModeProposal(
            failure_mode=FailureMode.BEARING_DEGRADATION, confidence=Confidence.HIGH,
            support_refs=[EvidenceRef(kind=EvidenceKind.THRESHOLD, id="BEARING_TEMP_DE_TRIP"),
                          EvidenceRef(kind=EvidenceKind.MANUAL, id="manual#bearing")],
            explanation="温振支持轴承异常，具体根因待核验"), insufficient_evidence=False)
    monkeypatch.setattr(nodes, "_structured", model)
    final = DiagnosisState.model_validate(run_diagnosis(s, report_path=str(tmp_path / "report.md")))
    assert final.manual.backend == "rag" and final.manual.generation_status == "OK"
    assert final.reasoning.method == "llm" and not final.reasoning.error
    assert final.safety.decision == "BLOCK"
    assert any(r.id == "manual#bearing" and r.locator == "manual.md" for r in final.delivery.traceability)
    assert final.delivery.action_items
    assert not final.workflow.degraded_steps
