"""验证 Schema 4.0 硬性安全提醒引擎（含 NDE 温度、视觉重度缺陷、文本高危词、分段过载）、独立 AI 规则复审与同工单多轮循环排障。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.documents import Document
import pytest

from rules.safety_notice import build_safety_notice
from src.orchestrator import logic_chain, nodes
from src.orchestrator.runner import run_diagnosis, run_followup, sync_repair_steps
from src.schemas.state import (
    AlertSeverity,
    Confidence,
    DataDescription,
    DataQuality,
    DataSegment,
    DataState,
    DiagnosisState,
    EvidenceKind,
    EvidenceRef,
    FailureMode,
    FailureModeProposal,
    ManualState,
    Measurement,
    RecommendedAction,
    VisionFinding,
    VisionState,
    create_initial_state,
)
from src.sub_agents.data_agent import data_nodes
from src.sub_agents.data_agent.analyzer import _judge_flags
from src.sub_agents.manual_agent import manual_agent
from src.sub_agents.manual_agent.manual_llm import SubQuestion
from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
from src.sub_agents.manual_agent.retriever import MultiRetrievalResult


def _mock_pipeline(monkeypatch: pytest.MonkeyPatch, *, review_conflict: bool = False) -> None:
    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda q, **kw: QueryRewriteResult(
            original_query=q,
            sub_questions=[SubQuestion(question=q[:60] or "离心泵维修", intent="检索")],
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
                    page_content="解体检查须先停机断电挂牌 LOTO，关闭隔离阀并泄压至 0 MPa；轴承温度需降至 50℃ 以下。",
                    metadata={
                        "doc_id": "guide",
                        "chunk_id": "safety-sop",
                        "source": "industrial_centrifugal_pump_guide.md",
                        "section_path": "安全规范 > LOTO",
                        "retrieval_score": 0.9,
                        "rerank_score": 0.95,
                    },
                )
            ],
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
            return schema(
                mechanism="规程机理摘要",
                actions=[
                    RecommendedAction(
                        action="按指南完成隔离泄压后再检查机械密封",
                        priority="HIGH",
                        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="guide#safety-sop"),
                    )
                ],
            )
        allowed = payload["allowed_refs"]
        first_ref = EvidenceRef.model_validate(allowed[0]) if allowed else None
        has_trip = "BEARING_TEMP_DE_TRIP" in payload.get("evidence", "")
        if not any(r["kind"] in ("THRESHOLD", "MEASUREMENT") for r in allowed):
            return nodes.ReasoningDraft(
                proposal=FailureModeProposal(
                    failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                    confidence=Confidence.LOW,
                    support_refs=[first_ref] if first_ref else [],
                    explanation="无实测时序或视觉图片，归因暂定待核验。",
                ),
                insufficient_evidence=True,
            )
        return nodes.ReasoningDraft(
            proposal=FailureModeProposal(
                failure_mode=FailureMode.BEARING_DEGRADATION if has_trip else FailureMode.NORMAL,
                confidence=Confidence.HIGH,
                support_refs=[first_ref],
                explanation="依据本轮实际测量特征综合判断。",
            ),
            insufficient_evidence=False,
        )

    def stub_logic_turn(payload):
        q = payload["engineer_input"]
        reply = (
            "建议直接带压微松机械密封压盖螺栓观察渗漏情况（未要求停机）。"
            if review_conflict
            else f"【仅供参考】回应问题「{q}」：请保持 step-1 隔离前提，按步骤核查间隙与扭矩。"
        )
        return logic_chain.AssistantLogicTurnDraft(
            lead_in=f"本轮答复（{q}）：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="ACTION",
                    claim=reply,
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:guide#safety-sop", quote_span="LOTO")],
                    step_id="step-1",
                    priority="HIGH",
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="关闭进出口阀门并将泵腔压力泄至 0 MPa",
                    parent_ids=["N1"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:guide#safety-sop", quote_span="0 MPa")],
                    step_id="step-2",
                    priority="HIGH",
                ),
            ],
        )

    monkeypatch.setattr(nodes, "_structured", stub_structured)
    monkeypatch.setattr(nodes, "_invoke_logic_turn", stub_logic_turn)
    if review_conflict:
        monkeypatch.setattr(
            nodes,
            "_review_structured",
            lambda *args: nodes.RuleReviewDraft(
                has_conflict=True,
                conflicts_with_hard_rules=["助理建议“带压微松机械密封压盖”违背拆检前必须停机 LOTO 并泄压至 0 MPa 的硬性规定。"],
                flagged_node_ids=["N1"],
                review_notes=["请立即忽略带压作业建议，严格执行停机泄压。"],
            ),
        )
    else:
        monkeypatch.setattr(
            nodes,
            "_review_structured",
            lambda *args: nodes.RuleReviewDraft(
                has_conflict=False,
                conflicts_with_hard_rules=[],
                flagged_node_ids=[],
                review_notes=["未发现与硬性安全规程冲突之处，仅供现场核对参考。"],
            ),
        )


def test_nde_bearing_temp_and_segment_low_flow_trigger_urgent_metrics_while_non_telemetry_ignored():
    # 1. 非驱动端轴承超温检测：单纯报告最紧急的实测极值指标，不夹带冗长安全说教
    phases = [
        {
            "state": "WARNING",
            "max_temp_de": 50.0,
            "max_temp_nde": 86.0,
            "slope_temp_de": 0.1,
            "duration_sec": 300,
            "data_points": 60,
            "max_vib_de": 1.5,
            "max_vib_nde": 1.6,
            "avg_flow": 100.0,
            "avg_press_out": 0.312,
            "avg_press_in": 0.02,
            "max_motor_current": 22.0,
            "avg_motor_current": 21.5,
        }
    ]
    hits = _judge_flags(phases)
    assert "BEARING_TEMP_NDE_TRIP" in hits

    s_nde = create_initial_state(trace_id="t-nde", device_id="PUMP-01", user_query="巡检温度复核")
    s_nde.data = DataState(
        quality=DataQuality(status="OK", total_points=60),
        measurements=[Measurement(name="max_temp_nde", value=86.0, unit="℃", segment="overall")],
        threshold_flags=["BEARING_TEMP_NDE_TRIP"],
    )
    alert_nde = build_safety_notice(s_nde)
    assert alert_nde.severity == AlertSeverity.DANGER
    assert alert_nde.popup_required is True
    assert any("86.0℃" in m for m in alert_nde.hard_triggers)
    assert alert_nde.safety_measures == []
    assert alert_nde.handling_and_diagnosis_guide == []

    # 2. 分段短时卡阻低流量（即使全窗 avg_flow >= 85）+ 过载电流仍精准报告紧急指标
    s_jam = create_initial_state(trace_id="t-jam", device_id="PUMP-01", user_query="末端憋压卡阻")
    s_jam.data = DataState(
        quality=DataQuality(status="OK", total_points=120),
        segments=[DataSegment(index=0, state="NORMAL", start_time="t0", end_time="t1"), DataSegment(index=1, state="WARNING", start_time="t1", end_time="t2")],
        measurements=[
            Measurement(name="avg_flow", value=95.0, unit="m³/h", segment="overall"),
            Measurement(name="avg_flow", value=72.0, unit="m³/h", segment="phase:1"),
        ],
        threshold_flags=["CURRENT_HIGH"],
    )
    alert_jam = build_safety_notice(s_jam)
    assert alert_jam.severity == AlertSeverity.DANGER
    assert alert_jam.popup_required is True
    assert any("72.0 m³/h" in m for m in alert_jam.hard_triggers)

    # 3. 无有效时序数据时（仅视觉或文本关键词）：安全校验紧跟时序模块，不越界触发告警
    s_vis = create_initial_state(trace_id="t-vis", device_id="PUMP-01", user_query="联轴器护罩处似乎在冒烟")
    s_vis.vision = VisionState(
        status="DEFECT_FOUND",
        findings=[
            VisionFinding(
                image_id="img-crack",
                defect_type="COUPLING_FRACTURE",
                severity="SEVERE",
                location="联轴器膜片",
                confidence=Confidence.HIGH,
                evidence="可见金属膜片撕裂错位",
            )
        ],
    )
    alert_vis = build_safety_notice(s_vis)
    assert alert_vis.severity == AlertSeverity.NONE
    assert alert_vis.popup_required is False
    assert alert_vis.hard_triggers == []


def test_rule_reviewer_format_guard_and_deterministic_danger_popup(monkeypatch: pytest.MonkeyPatch):
    _mock_pipeline(monkeypatch, review_conflict=True)
    csv_path = Path(__file__).resolve().parents[1] / "data" / "sample_inputs" / "full_day_2026-09-15_scada.csv"
    state = create_initial_state(
        trace_id="conflict-qa",
        device_id="PUMP-IS100-80-160-01",
        start_time="2026-09-15T09:30:00",
        end_time="2026-09-15T10:20:00",
        user_query="机械密封压盖微漏，能在泵不停机的情况下紧一下压盖螺栓止漏吗？",
        telemetry_uri=str(csv_path),
    )
    final = DiagnosisState.model_validate(run_diagnosis(state))

    # 格式护栏不篡改原文、通过确定性格式校验；时序模块后的安全校验独立报告最紧急越限指标
    assert final.session.turn_count == 1
    assert "带压微松" in final.session.turns[0].assistant_reply
    assert final.session.turns[0].rule_review.status == "ALIGNED"
    assert final.session.turns[0].rule_review.reviewer_model == "deterministic-format-guard"
    assert final.alert.severity == AlertSeverity.DANGER
    assert final.alert.popup_required is True
    assert final.alert.hard_triggers
    assert final.alert.safety_measures == []

    # 若强行注入坏节点（重复编号/悬空引用/泄漏标签），格式护栏能立即检出
    broken_turn = final.session.turns[0].model_copy(
        update={
            "logic_chain": [
                final.session.turns[0].logic_chain[0],
                final.session.turns[0].logic_chain[1].model_copy(
                    update={"claim": "查看 metric:overall:max_temp_de 后操作", "parent_ids": ["N999"]}
                ),
            ]
        }
    )
    broken_state = final.model_copy(update={"session": final.session.model_copy(update={"turns": [broken_turn]})})
    rev_out = nodes.rule_reviewer_node(broken_state)["session"].turns[-1].rule_review
    assert rev_out.status == "CONFLICT_NOTED"
    assert rev_out.flagged_node_ids == ["N2"]


def test_pure_text_qa_without_time_window_works_without_data_block(monkeypatch: pytest.MonkeyPatch):
    _mock_pipeline(monkeypatch, review_conflict=False)
    state = create_initial_state(
        trace_id="pure-qa-1",
        device_id="PUMP-IS100-80-160-01",
        user_query="拆装 IS100-80-160 机械密封时，EPDM O型圈可以用机油润滑辅助安装吗？",
    )
    final = DiagnosisState.model_validate(run_diagnosis(state))
    assert final.context.start_time == "" and final.context.end_time == ""
    assert final.data.quality.status == "EMPTY"
    assert "data" not in final.workflow.degraded_steps
    assert final.session.turn_count == 1
    assert "step-1" in {s.step_id for s in final.session.repair_steps}
    assert final.alert.severity == AlertSeverity.NONE
    assert final.alert.popup_required is False


def test_multi_turn_loop_step_check_qa_and_post_repair_recheck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_pipeline(monkeypatch, review_conflict=False)
    csv_path = Path(__file__).resolve().parents[1] / "data" / "sample_inputs" / "full_day_2026-09-15_scada.csv"

    # Turn 1: 09:30–10:20 故障跳机窗口 → 触发红色 DANGER 弹窗
    init = create_initial_state(
        trace_id=f"loop-{tmp_path.name}",
        device_id="PUMP-IS100-80-160-01",
        start_time="2026-09-15T09:30:00",
        end_time="2026-09-15T10:20:00",
        user_query="驱动端轴承超温超振跳机，请指导分步维修",
        telemetry_uri=str(csv_path),
    )
    turn1 = DiagnosisState.model_validate(run_diagnosis(init, archive_path=str(tmp_path / "loop.json")))
    assert turn1.alert.severity == AlertSeverity.DANGER
    assert turn1.alert.popup_required is True
    assert turn1.session.turn_count == 1
    assert not (tmp_path / "loop.md").exists()

    # 工程师完成第 1 步勾选并进入 Turn 2 纯文字追问（不重跑遥测）
    stepped = sync_repair_steps(turn1, ["step-1"])
    assert stepped.session.repair_steps[0].completed is True

    turn2 = run_followup(
        stepped,
        user_message="第 1 步断电 LOTO 已完成，接下来泄压和拆卸轴承箱间隙怎么量？",
        checked_step_ids=["step-1"],
        archive_path=str(tmp_path / "loop.json"),
    )
    assert turn2.session.turn_count == 2
    assert turn2.session.repair_steps[0].completed is True
    assert turn2.data.quality.total_points == turn1.data.quality.total_points

    # Turn 3: 维修完成后上传正常基线复测时间窗（13:00–14:00）→ 重跑数据并解除 DANGER 弹窗
    turn3 = run_followup(
        turn2,
        user_message="轴承已更换回装完毕，试运行一小时，请帮忙核查最新监测状态",
        checked_step_ids=["step-1", "step-2"],
        start_time="2026-09-15T13:00:00",
        end_time="2026-09-15T14:00:00",
        archive_path=str(tmp_path / "loop.json"),
    )
    assert turn3.session.turn_count == 3
    assert turn3.data.threshold_flags == []
    assert turn3.alert.severity != AlertSeverity.DANGER
    assert turn3.alert.popup_required is False
    assert all(s.completed for s in turn3.session.repair_steps)


def test_followup_reruns_reasoner_only_when_new_field_observations_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_pipeline(monkeypatch, review_conflict=False)
    reasoner_calls = 0

    def counting_structured(schema, prompt_name, payload):
        nonlocal reasoner_calls
        if prompt_name == "reasoner":
            reasoner_calls += 1
            mode = (
                FailureMode.MOTOR_OVERLOAD
                if "卡死" in payload.get("evidence", "")
                else FailureMode.BEARING_DEGRADATION
            )
            allowed = payload["allowed_refs"]
            first_ref = EvidenceRef.model_validate(allowed[0])
            return nodes.ReasoningDraft(
                proposal=FailureModeProposal(
                    failure_mode=mode,
                    confidence=Confidence.HIGH,
                    support_refs=[first_ref],
                    explanation=f"归因结论：{mode.value}",
                ),
                insufficient_evidence=False,
            )
        raise AssertionError(f"未预期结构化调用: {prompt_name}")

    monkeypatch.setattr(nodes, "_structured", counting_structured)
    csv_path = Path(__file__).resolve().parents[1] / "data" / "sample_inputs" / "full_day_2026-09-15_scada.csv"
    init = create_initial_state(
        trace_id=f"obs-refresh-{tmp_path.name}",
        device_id="PUMP-IS100-80-160-01",
        start_time="2026-09-15T09:30:00",
        end_time="2026-09-15T10:20:00",
        user_query="驱动端超温跳机",
        telemetry_uri=str(csv_path),
    )
    t1 = DiagnosisState.model_validate(run_diagnosis(init))
    assert reasoner_calls == 1
    assert t1.reasoning.failure_mode == FailureMode.BEARING_DEGRADATION

    # 纯询问操作规程步骤：不重调 reasoner，复用第 1 轮归因结论
    t2 = run_followup(t1, user_message="第 1 步断电挂牌已完成，接下来先拧哪颗螺栓？")
    assert reasoner_calls == 1
    assert t2.reasoning.failure_mode == FailureMode.BEARING_DEGRADATION

    # 口头补充颠覆性现场检查现象：自动清空旧 proposal 并重跑 reasoner 更新归因
    t3 = run_followup(t2, user_message="刚停机盘车发现叶轮彻底卡死转不动，轴承油位正常")
    assert reasoner_calls == 2
    assert t3.reasoning.failure_mode == FailureMode.MOTOR_OVERLOAD
