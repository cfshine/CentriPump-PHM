"""主图节点真实接口契约测试（受控结构化输出替身，确保单测快速幂等）。"""

from langchain_core.documents import Document
import pytest

from rules.safety_notice import build_safety_notice
from src.orchestrator import logic_chain, nodes
from src.schemas.state import (
    AlertSeverity,
    AlertState,
    Confidence,
    DataQuality,
    DataState,
    DiagnosisState,
    EngineerTextState,
    EvidenceKind,
    EvidenceRef,
    FailureMode,
    FailureModeProposal,
    ManualState,
    Measurement,
    RecommendedAction,
    RepairStep,
    SessionState,
    create_initial_state,
)


def state():
    return create_initial_state(
        trace_id="node-test",
        device_id="PUMP-TEST",
        start_time="2026-11-17T08:00:00+08:00",
        end_time="2026-11-17T08:30:00+08:00",
        user_query="轴承发热，请排查。",
    )


def measured_state():
    s = state()
    s.data = DataState(
        quality=DataQuality(status="OK", total_points=361),
        measurements=[Measurement(name="max_temp_de", value=85, unit="℃")],
        threshold_flags=["BEARING_TEMP_DE_TRIP"],
    )
    s.engineer_text = EngineerTextState(
        status="RECORDED",
        text=s.context.user_query,
        summary=s.context.user_query,
        observations=["轴承发热"],
    )
    s.workflow = nodes.evidence_merge_node(s)["workflow"]
    return s


def test_start_normalizes_utc_and_rejects_reversed_window_and_allows_qa():
    s = state()
    assert nodes.start_node(s)["context"].start_time == "2026-11-17T00:00:00"
    s.context.end_time = "2026-11-16T00:00:00"
    with pytest.raises(ValueError, match="起点"):
        nodes.start_node(s)

    qa = create_initial_state(trace_id="qa-only", device_id="PUMP-TEST", user_query="机封压盖螺栓紧固扭矩是多少？")
    ctx_out = nodes.start_node(qa)["context"]
    assert ctx_out.start_time == "" and ctx_out.end_time == ""


def test_engineer_text_is_deterministic_without_llm(monkeypatch):
    def fail_structured(*args):
        raise AssertionError("engineer_text 不应调用大模型")

    monkeypatch.setattr(nodes, "_structured", fail_structured)
    s = state()
    s.context.user_query = "驱动端轴承温度85℃，伴随刺耳摩擦声，请帮忙排查如何停机！\n[附件 log.txt]\n额外日志内容"
    result = nodes.engineer_text_node(s)["engineer_text"]
    assert result.status == "RECORDED"
    assert all(obs in s.context.user_query for obs in result.observations)
    assert "额外日志内容" not in "".join(result.observations)
    assert any("排查" in req or "停机" in req for req in result.requests)


def test_data_summarize_is_deterministic_without_llm():
    from pathlib import Path
    from src.schemas.state import DataAgentState, DataRequest
    from src.sub_agents.data_agent import data_nodes

    csv_path = Path(__file__).resolve().parents[1] / "data" / "sample_inputs" / "full_day_2026-09-15_scada.csv"
    private = DataAgentState(
        request=DataRequest(
            trace_id="det-summarize-test",
            invocation_id="det-summarize-inv",
            device_id="PUMP-IS100-80-160-01",
            start_time="2026-09-15T09:30:00",
            end_time="2026-09-15T10:20:00",
            telemetry_uri=str(csv_path),
        )
    )
    private = private.model_copy(update=data_nodes.fetch_node(private))
    private = private.model_copy(update=data_nodes.analyze_node(private))
    out = data_nodes.summarize_node(private)["data"]
    assert out.quality.status == "OK"
    assert out.semantic_status == "OK"
    assert 1 <= len(out.descriptions) <= 6
    assert any(d.kind == "TREND" for d in out.descriptions)
    assert any(d.kind == "THRESHOLD" for d in out.descriptions)
    allowed = data_nodes._evidence_whitelist(
        data_nodes._overall_view(out, private.request),
        data_nodes._phase_views(out),
        out.threshold_flags,
    )
    assert all(ev in allowed for d in out.descriptions for ev in d.evidence)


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
    monkeypatch.setattr(
        nodes,
        "_structured",
        lambda *args: nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.BEARING_DEGRADATION,
                confidence=Confidence.MEDIUM,
                support_refs=[ref],
                explanation="温升支持轴承异常候选",
            ),
            insufficient_evidence=False,
        ),
    )
    result = nodes.reasoner_node(s)
    assert bool(result["reasoning"].error) == bad_ref
    if bad_ref:
        assert "reasoner" in result["workflow"].degraded_steps
    else:
        assert result["reasoning"].failure_mode == FailureMode.BEARING_DEGRADATION


def test_safety_notice_alerts_on_de_or_nde_trip_without_modifying_manual_actions():
    s = measured_state()
    s.manual = ManualState(
        status="HIT",
        actions=[
            RecommendedAction(
                action="停机自然冷却至 50℃ 以下后排查油脂",
                priority="HIGH",
                source_ref=EvidenceRef(kind=EvidenceKind.THRESHOLD, id="BEARING_TEMP_DE_TRIP"),
            )
        ],
    )
    alert = build_safety_notice(s)
    assert alert.severity == AlertSeverity.DANGER
    assert alert.popup_required is True
    assert s.manual.actions[0].action == "停机自然冷却至 50℃ 以下后排查油脂"


def test_archiver_summarizes_session_alert_and_traceability():
    s = measured_state()
    s.alert = build_safety_notice(s)
    s.session = SessionState(
        turn_count=1,
        repair_steps=[RepairStep(step_id="step-1", instruction="执行 LOTO 并降温后盘车检查")],
    )
    archive = nodes.archiver_node(s)["archive"]
    assert archive.archive_sha256
    assert archive.archived_at
    assert any(r.id == "max_temp_de" for r in archive.traceability)
    assert any(r.id == f"alert:{s.alert.alert_id}" for r in archive.traceability)


def test_semantic_failure_preserves_measurements(monkeypatch):
    from src.schemas.state import DataAgentState, DataRequest
    from src.sub_agents.data_agent import data_nodes

    s = measured_state()

    def fail(*args):
        raise TimeoutError("test timeout")

    monkeypatch.setattr(data_nodes, "_summarize_impl", fail)
    private = DataAgentState(
        request=DataRequest(
            trace_id=s.context.trace_id,
            invocation_id="test-data",
            device_id=s.context.device_id,
            start_time=s.context.start_time,
            end_time=s.context.end_time,
        ),
        data=s.data,
    )
    result = data_nodes.summarize_node(private)["data"]
    assert result.quality.status == "OK"
    assert result.measurements == s.data.measurements
    assert result.semantic_status == "FAILED"


def test_full_online_graph_contract_with_rag_alert_and_review(tmp_path, monkeypatch):
    """真实主图、CSV、State 端到端契约测试。"""
    import scripts.run_demo as demo
    from src.orchestrator.runner import run_diagnosis
    from src.sub_agents.data_agent import data_nodes
    from src.sub_agents.manual_agent import manual_agent
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
    from src.sub_agents.manual_agent.retriever import MultiRetrievalResult

    (tmp_path / "data/sample_inputs").mkdir(parents=True)
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    csv_path = demo.create_case()
    s = create_initial_state(
        trace_id="online-contract-" + tmp_path.name,
        device_id="PUMP-DEMO-BEARING-01",
        start_time="2026-11-17T00:00:00",
        end_time="2026-11-17T00:30:00",
        user_query="轴承发热，请排查。",
        telemetry_uri=str(csv_path),
    )
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda *args, **kwargs: MultiRetrievalResult(
            reranked=True,
            documents=[
                Document(
                    page_content="停机隔离后检查轴承。",
                    metadata={
                        "doc_id": "manual",
                        "chunk_id": "bearing",
                        "source": "manual.md",
                        "retrieval_score": 0.8,
                        "rerank_score": 0.9,
                    },
                )
            ],
        ),
    )
    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda *args, **kwargs: QueryRewriteResult(
            original_query="轴承",
            sub_questions=[SubQuestion(question="轴承", intent="检索")],
        ),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(data_nodes, "_summarize_impl", lambda state: data_nodes._data_update(state, semantic_status="OK"))

    def model(schema, prompt, payload):
        if schema is nodes.TextExtraction:
            return schema(summary="轴承发热", observations=["轴承发热"])
        if schema is nodes.ManualSynthesis:
            return schema(
                mechanism="轴承异常候选",
                actions=[
                    RecommendedAction(
                        action="停机隔离后检查轴承",
                        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="manual#bearing"),
                    )
                ],
            )
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.BEARING_DEGRADATION,
                confidence=Confidence.HIGH,
                support_refs=[
                    EvidenceRef(kind=EvidenceKind.THRESHOLD, id="BEARING_TEMP_DE_TRIP"),
                    EvidenceRef(kind=EvidenceKind.MANUAL, id="manual#bearing"),
                ],
                explanation="温振支持轴承异常，具体根因待核验",
            ),
            insufficient_evidence=False,
        )

    def fake_logic_turn(payload):
        return logic_chain.AssistantLogicTurnDraft(
            lead_in="依据实测与手册给出排查逻辑：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="OBSERVATION",
                    claim="驱动端轴承温度达到 85.5℃ 停机线。",
                    bindings=[logic_chain.BindingTargetInput(source_id="flag:BEARING_TEMP_DE_TRIP", quote_span="BEARING_TEMP_DE_TRIP")],
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="请先停机断电挂牌并自然冷却至 50℃ 以下，再拆卸轴承箱核查油脂（仅供参考）。",
                    parent_ids=["N1"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:manual#bearing", quote_span="停机隔离后检查轴承")],
                    step_id="step-1",
                    priority="HIGH",
                ),
            ],
        )

    monkeypatch.setattr(nodes, "_structured", model)
    monkeypatch.setattr(nodes, "_invoke_logic_turn", fake_logic_turn)
    monkeypatch.setattr(
        nodes,
        "_review_structured",
        lambda *args: nodes.RuleReviewDraft(has_conflict=False, review_notes=["未发现与硬性规则冲突。"]),
    )
    archive_file = tmp_path / "archive.json"
    final = DiagnosisState.model_validate(run_diagnosis(s, archive_path=str(archive_file)))
    assert final.manual.generation_status == "SKIPPED"
    assert final.manual.status == "HIT" and final.manual.evidences
    assert not final.reasoning.error and final.reasoning.proposal is not None
    assert final.alert.severity == AlertSeverity.DANGER
    assert final.alert.popup_required is True
    assert final.session.turn_count == 1
    assert len(final.session.turns[0].logic_chain) == 2
    assert final.session.turns[0].logic_chain[1].bindings[0].source_id == "manual:manual#bearing"
    assert final.session.turns[0].rule_review.status == "ALIGNED"
    assert any(r.id == "manual#bearing" and r.locator == "manual.md" for r in final.archive.traceability)
    assert archive_file.is_file()
    assert not archive_file.with_suffix(".md").exists()
    assert not final.workflow.degraded_steps


def test_post_rag_branching_skips_reasoner_on_pure_qa_and_runs_on_defect(monkeypatch):
    from src.orchestrator.graph import route_after_manual
    from src.orchestrator.runner import run_diagnosis
    from src.schemas.state import VisionState
    from src.sub_agents.manual_agent import manual_agent
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
    from src.sub_agents.manual_agent.retriever import MultiRetrievalResult

    s_qa = create_initial_state(trace_id="route-qa", device_id="PUMP-01", user_query="EPDM 密封圈可以用机油吗")
    assert route_after_manual(s_qa) == "assistant_reply"
    s_defect = s_qa.model_copy(update={"vision": VisionState(status="DEFECT_FOUND")})
    assert route_after_manual(s_defect) == "reasoner"

    rag_called = {"rewrite": 0, "retrieve": 0, "reasoner": 0}
    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: (
            rag_called.__setitem__("rewrite", rag_called["rewrite"] + 1)
            or QueryRewriteResult(original_query=q, sub_questions=[SubQuestion(question=q, intent="检索")])
        ),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda res: [])
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda *a, **kw: (
            rag_called.__setitem__("retrieve", rag_called["retrieve"] + 1)
            or MultiRetrievalResult(
                reranked=True,
                documents=[
                    Document(
                        page_content="EPDM 乙丙橡胶严禁使用矿物油润滑。",
                        metadata={"doc_id": "g", "chunk_id": "epdm", "source": "guide.md", "retrieval_score": 0.9, "rerank_score": 0.96},
                    )
                ],
            )
        ),
    )

    def stub_structured(schema, prompt, payload):
        if schema is nodes.TextExtraction:
            return schema(summary=payload["text"], observations=[payload["text"]])
        rag_called["reasoner"] += 1
        raise AssertionError("纯问答短链不应触发 reasoner")

    monkeypatch.setattr(nodes, "_structured", stub_structured)
    monkeypatch.setattr(
        nodes,
        "_invoke_logic_turn",
        lambda payload: logic_chain.AssistantLogicTurnDraft(
            lead_in="严禁在 EPDM 密封件上使用矿物油。",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="ACTION",
                    claim="EPDM 乙丙橡胶密封件严禁使用矿物油类润滑。",
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:g#epdm", quote_span="EPDM")],
                    step_id="step-1",
                    priority="HIGH",
                )
            ],
        ),
    )
    monkeypatch.setattr(
        nodes,
        "_review_structured",
        lambda *a: nodes.RuleReviewDraft(has_conflict=False, review_notes=["合规"]),
    )

    final = DiagnosisState.model_validate(run_diagnosis(s_qa))
    assert rag_called == {"rewrite": 1, "retrieve": 1, "reasoner": 0}
    assert final.manual.status == "HIT"
    assert final.manual.generation_status == "SKIPPED"
    assert final.reasoning.proposal is None
    assert final.session.turns[0].rule_review.status == "ALIGNED"
