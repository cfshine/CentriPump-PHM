"""State 契约、checkpoint serde 与节点所有权测试（Schema 5.0）。"""

from __future__ import annotations

from pydantic import ValidationError
import pytest

from src.schemas.state import (
    NODE_OUTPUT_WHITELIST,
    AlarmState,
    AlertSeverity,
    AlertState,
    AnchorTargetKind,
    ArchiveState,
    Confidence,
    ContextState,
    ConversationTurn,
    DataQuality,
    DataState,
    EvidenceKind,
    EvidenceRef,
    EvidenceSource,
    FailureMode,
    FailureModeProposal,
    Hypothesis,
    LogicBinding,
    LogicNode,
    LogicNodeKind,
    Measurement,
    ReasoningState,
    RepairStep,
    RuleReviewResult,
    SessionState,
    VisionFinding,
    VisionState,
    assert_serde_roundtrip,
    create_initial_state,
    validate_node_update,
)


def _rich_state():
    return create_initial_state(
        trace_id="trace-contract",
        device_id="PUMP-IS100-80-160-01",
        user_query="轴承温度持续升高",
    ).model_copy(
        update={
            "data": DataState(
                quality=DataQuality(status="OK", total_points=120),
                measurements=[
                    Measurement(
                        name="max_temp_de",
                        value=78.5,
                        unit="℃",
                        segment="overall",
                        start_time="2026-09-13T07:30:00",
                        end_time="2026-09-13T08:09:55",
                    )
                ],
                threshold_flags=["BEARING_TEMP_DE_WARN"],
            ),
            "vision": VisionState(
                status="DEFECT_FOUND",
                findings=[
                    VisionFinding(
                        image_id="img-1",
                        defect_type="LEAK",
                        severity="MODERATE",
                        location="机械密封压盖",
                        confidence=Confidence.HIGH,
                        evidence="压盖下方可见连续液流",
                    )
                ],
                summary="发现机械密封渗漏",
            ),
            "reasoning": ReasoningState(
                proposal=FailureModeProposal(
                    failure_mode=FailureMode.BEARING_DEGRADATION,
                    confidence=Confidence.MEDIUM,
                    support_refs=[
                        EvidenceRef(
                            kind=EvidenceKind.THRESHOLD,
                            id="BEARING_TEMP_DE_WARN",
                            locator="rules/thresholds.py",
                        )
                    ],
                ),
                hypotheses=[
                    Hypothesis(
                        failure_mode=FailureMode.BEARING_DEGRADATION,
                        confidence=Confidence.MEDIUM,
                        support_refs=[
                            EvidenceRef(
                                kind=EvidenceKind.THRESHOLD,
                                id="BEARING_TEMP_DE_WARN",
                            )
                        ],
                        status="SUPPORTED",
                    )
                ],
                evidence_sources=[EvidenceSource.DATA, EvidenceSource.VISION],
            ),
            "alert": AlertState(
                severity=AlertSeverity.DANGER,
                popup_required=True,
                has_ai_conflict=False,
                alert_id="deadbeef12345678",
                title="高危安全提醒",
                hard_triggers=["驱动端超温预警"],
                safety_measures=["停机并执行 LOTO"],
                handling_and_diagnosis_guide=["冷却至 50℃ 以下再核查润滑状态"],
            ),
            "session": SessionState(
                turn_count=1,
                repair_steps=[
                    RepairStep(
                        step_id="step-1",
                        instruction="停机挂牌上锁后检查轴承箱油脂状态",
                        priority="HIGH",
                        source_ref=EvidenceRef(
                            kind=EvidenceKind.THRESHOLD,
                            id="BEARING_TEMP_DE_WARN",
                            locator="data.threshold_flags",
                        ),
                        origin_turn_index=1,
                        origin_node_id="N2",
                        completed=True,
                        completed_at="2026-11-21T10:00:00",
                    )
                ],
                turns=[
                    ConversationTurn(
                        turn_index=1,
                        created_at="2026-11-21T09:58:00",
                        engineer_input="轴承温度持续升高怎么办？",
                        lead_in="结合温度指标如下：",
                        logic_chain=[
                            LogicNode(
                                node_id="N1",
                                kind=LogicNodeKind.OBSERVATION,
                                claim="驱动端最高温度达 78.5℃。",
                                bindings=[
                                    LogicBinding(
                                        source_id="metric:overall:max_temp_de",
                                        target_kind=AnchorTargetKind.MEASUREMENT,
                                        target_label="驱动端最高轴承温度",
                                        quote_span="78.5",
                                    )
                                ],
                            ),
                            LogicNode(
                                node_id="N2",
                                kind=LogicNodeKind.ACTION,
                                claim="停机挂牌上锁后检查轴承箱油脂状态。",
                                parent_ids=["N1"],
                                linked_step_id="step-1",
                            ),
                        ],
                        assistant_reply="结合温度指标如下：\n驱动端最高温度达 78.5℃。\n停机挂牌上锁后检查轴承箱油脂状态。",
                        rule_review=RuleReviewResult(
                            status="ALIGNED",
                            reviewer_model="deepseek-flash",
                            flagged_node_ids=[],
                            review_notes=["未发现与硬性规范冲突。"],
                        ),
                        alert_severity=AlertSeverity.DANGER,
                    )
                ],
            ),
            "archive": ArchiveState(
                archived_at="2026-11-21T10:00:00",
                archive_sha256="a" * 64,
                traceability=[
                    EvidenceRef(kind=EvidenceKind.VISION, id="img-1", locator="机械密封压盖")
                ],
            ),
        }
    )


def test_identity_fields_are_required_and_legacy_fields_rejected():
    with pytest.raises(ValidationError):
        create_initial_state(trace_id="", device_id="PUMP-01")
    with pytest.raises(ValidationError):
        create_initial_state(trace_id="trace-1", device_id="")
    with pytest.raises(ValidationError):
        ContextState(trace_id="trace-1", device_id="PUMP-01", analysis_mode="offline")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        SessionState(status="OPEN")  # type: ignore[call-arg]


def test_missing_alarm_codes_are_empty_lists_not_sentinels():
    alarms = AlarmState()
    assert alarms.effective == []
    assert alarms.last == []
    assert alarms.all == []


def test_full_state_and_session_alert_survive_checkpoint_serde_roundtrip():
    state = _rich_state()
    assert state.workflow.schema_version == "5.0"
    assert_serde_roundtrip(state, path="DiagnosisState")


def test_node_output_whitelist_accepts_owned_key():
    validate_node_update(
        "archiver",
        {"archive": ArchiveState(archive_sha256="c" * 64)},
    )


def test_node_output_whitelist_rejects_cross_write():
    with pytest.raises(ValueError):
        validate_node_update("data", {"vision": VisionState()})


def test_node_output_requires_registration():
    with pytest.raises(KeyError):
        validate_node_update("unregistered_node", {})


def test_main_graph_nodes_are_all_registered():
    from src.orchestrator.graph import diagnosis_graph

    graph_nodes = set(diagnosis_graph.get_graph().nodes) - {"__start__", "__end__"}
    assert graph_nodes == {
        "start_node",
        "engineer_text",
        "data",
        "vision",
        "evidence_merge",
        "manual",
        "reasoner",
        "safety_notice",
        "assistant_reply",
        "rule_reviewer",
        "archiver",
    }
    assert graph_nodes <= set(NODE_OUTPUT_WHITELIST)


def test_nodes_only_return_owned_keys_at_runtime(monkeypatch: pytest.MonkeyPatch):
    from src.orchestrator import nodes

    monkeypatch.setattr(
        nodes,
        "_structured",
        lambda *args: nodes.TextExtraction(summary="现场有异响", observations=["现场有异响"]),
    )
    state = create_initial_state(
        trace_id="trace-runtime",
        device_id="PUMP-01",
        user_query="现场有异响",
    )
    assert set(nodes.engineer_text_node(state)) == {"engineer_text"}
    assert set(nodes.start_node(state)) == {"context"}


def test_measurement_requires_unit_and_times_are_optional():
    with pytest.raises(ValidationError):
        Measurement(name="rms", value=12.3, unit="")
    measurement = Measurement(name="rms", value=12.3, unit="mm/s")
    assert measurement.segment == "overall"
