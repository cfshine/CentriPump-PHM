"""验证 Schema 5.0 诊断逻辑链隐藏绑定工具、上下游文本脱敏隔离、AI 复审节点标注与纯 JSON 会话存档。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, ToolMessage
import pytest
from sqlalchemy import select

from src.orchestrator import logic_chain, nodes
from src.orchestrator.runner import write_state_archive
from src.schemas.state import (
    AnchorTargetKind,
    Confidence,
    DataQuality,
    DataSegment,
    DataState,
    DiagnosisState,
    EngineerTextState,
    EvidenceKind,
    EvidenceRef,
    LogicNodeKind,
    ManualEvidence,
    ManualState,
    Measurement,
    RepairStep,
    VisionFinding,
    VisionState,
    create_initial_state,
)
from src.utils.database import get_db_session
from src.utils.execution_store import ExecutionRecord, invoke_tool_loop_recorded


def _sample_rich_state() -> DiagnosisState:
    s = create_initial_state(
        trace_id="logic-test-01",
        device_id="PUMP-IS100-80-160-01",
        start_time="2026-09-15T09:30:00",
        end_time="2026-09-15T10:20:00",
        user_query="驱动端轴承箱温度升到85℃，伴随刺耳摩擦声，请核查是否需要立即停机。",
        alarm_code="TAHH-101",
    )
    s.engineer_text = EngineerTextState(
        status="RECORDED",
        text=s.context.user_query,
        summary="驱动端温升与摩擦异响",
        observations=["伴随刺耳摩擦声"],
        requests=["核查停机需求"],
    )
    s.data = DataState(
        quality=DataQuality(status="OK", total_points=120),
        measurements=[
            Measurement(name="max_temp_de", value=86.5, unit="℃", segment="overall"),
            Measurement(name="avg_flow", value=74.0, unit="m³/h", segment="phase:1"),
        ],
        segments=[
            DataSegment(index=0, state="NORMAL", start_time="2026-09-15T09:30:00", end_time="2026-09-15T09:50:00", data_points=60),
            DataSegment(index=1, state="WARNING", start_time="2026-09-15T09:50:00", end_time="2026-09-15T10:20:00", data_points=60, rule_hits=["BEARING_TEMP_DE_TRIP"]),
        ],
        threshold_flags=["BEARING_TEMP_DE_TRIP"],
    )
    s.vision = VisionState(
        status="DEFECT_FOUND",
        findings=[
            VisionFinding(
                image_id="img-1",
                defect_type="BEARING_OVERHEAT",
                severity="SEVERE",
                location="驱动端轴承箱",
                confidence=Confidence.HIGH,
                evidence="可见局部高温热斑",
            )
        ],
    )
    s.manual = ManualState(
        status="HIT",
        evidences=[
            ManualEvidence(
                doc_id="guide",
                chunk_id="c03",
                section="第三篇 轴承干磨",
                quote="驱动端轴承温度达到80℃触发停机线，必须断电挂牌 LOTO 并冷却至50℃以下。",
                locator="data/manuals/industrial_centrifugal_pump_guide.md",
                channel="DENSE",
                score=0.92,
            )
        ],
        mechanism="润滑失效干磨导致温升和擦碰噪声。",
    )
    s.workflow = nodes.evidence_merge_node(s)["workflow"]
    s.workflow = s.workflow.model_copy(
        update={
            "evidence_refs": list(s.workflow.evidence_refs)
            + [EvidenceRef(kind=EvidenceKind.MANUAL, id="guide#c03", locator="data/manuals/industrial_centrifugal_pump_guide.md")]
        }
    )
    return s


def test_catalog_and_materialize_bindings_sanitization_and_offset():
    s = _sample_rich_state()
    canonical = {(r.kind, r.id): r for r in s.workflow.evidence_refs}
    catalog = logic_chain.build_upstream_catalog(
        s,
        turn_index=1,
        engineer_input=s.context.user_query,
        existing_steps=[],
    )
    assert "metric:overall:max_temp_de" in catalog
    assert "flag:BEARING_TEMP_DE_TRIP" in catalog
    assert "obs:0" in catalog
    assert "manual:guide#c03" in catalog
    assert "vision:img-1:0" in catalog
    assert "alarm:TAHH-101" in catalog

    draft = logic_chain.AssistantLogicTurnDraft(
        lead_in="结合实测与规程给出逻辑判断 [turn:1:engineer]：",
        nodes=[
            logic_chain.EmitLogicNodeTool(
                node_id="N1",
                kind="OBSERVATION",
                claim="驱动端温度高达86.5℃ (metric:overall:max_temp_de)，现场报告存在摩擦音 [obs:0]。",
                bindings=[
                    logic_chain.BindingTargetInput(source_id="obs:0", quote_span=""),
                    logic_chain.BindingTargetInput(source_id="", quote_span="达到80℃触发停机线"),
                    logic_chain.BindingTargetInput(source_id="fabricated:id", quote_span="不存在的子串"),
                ],
            ),
            logic_chain.EmitLogicNodeTool(
                node_id="N2",
                kind="INFERENCE",
                claim="支持轴承干磨退化判断 [N1]（manual:guide#c03）。",
                parent_ids=["N1", "N99", "N2"],
                bindings=[
                    logic_chain.BindingTargetInput(source_id="flag:BEARING_TEMP_DE_TRIP", quote_span="BEARING_TEMP_DE_TRIP"),
                ],
            ),
            logic_chain.EmitLogicNodeTool(
                node_id="N3",
                kind="ACTION",
                claim="立即停机执行 LOTO 并冷却至 50℃ 以下后开盖。",
                parent_ids=["N2"],
                bindings=[
                    logic_chain.BindingTargetInput(source_id="manual:guide#c03", quote_span="冷却至50℃以下"),
                ],
                step_id="step-1",
                priority="HIGH",
            ),
        ],
    )

    lead_in, chain, reply, cited_refs, steps = logic_chain.materialize_logic_turn(
        draft, catalog, [], canonical, turn_index=1
    )

    # 1. 上下文与用户完全不可见内部标识
    for visible in (lead_in, reply, *(n.claim for n in chain)):
        assert "metric:" not in visible
        assert "manual:" not in visible
        assert "turn:" not in visible
        assert "obs:" not in visible
        assert "[N1]" not in visible
        assert "N99" not in visible

    # 2. 程序上准确完成绑定与字符偏移定位（obs:0 归一到 turn:1:engineer，子串反查归一到 manual:guide#c03，虚构绑定被剥离）
    assert len(chain) == 3
    n1_sources = {b.source_id for b in chain[0].bindings}
    assert n1_sources == {"turn:1:engineer", "manual:guide#c03"}
    eng_b = next(b for b in chain[0].bindings if b.source_id == "turn:1:engineer")
    assert eng_b.target_kind == AnchorTargetKind.ENGINEER_TEXT
    assert eng_b.quote_span == "伴随刺耳摩擦声"
    assert eng_b.char_start == s.context.user_query.find("伴随刺耳摩擦声")

    # 3. 父节点去除了自指与未出现的节点 N99
    assert chain[1].parent_ids == ["N1"]
    assert chain[2].kind == LogicNodeKind.ACTION
    assert chain[2].linked_step_id == "step-1"
    assert any(r.id == "guide#c03" for r in cited_refs)
    assert len(steps) == 1 and steps[0].origin_node_id == "N3"


def test_prior_turns_context_excludes_internal_bindings_and_reviewer_flags_nodes(monkeypatch: pytest.MonkeyPatch):
    s = _sample_rich_state()
    captured_payloads: list[dict] = []

    def fake_logic(payload: dict):
        captured_payloads.append(payload)
        turn_no = len(captured_payloads)
        return logic_chain.AssistantLogicTurnDraft(
            lead_in=f"第{turn_no}轮答复：",
            nodes=[
                logic_chain.EmitLogicNodeTool(
                    node_id="N1",
                    kind="OBSERVATION",
                    claim="驱动端温度 86.5℃，已过停机红线。",
                    bindings=[logic_chain.BindingTargetInput(source_id="metric:overall:max_temp_de", quote_span="86.5")],
                ),
                logic_chain.EmitLogicNodeTool(
                    node_id="N2",
                    kind="ACTION",
                    claim="立即停机执行 LOTO 并冷却至 50℃ 以下后拆检。",
                    parent_ids=["N1"],
                    bindings=[logic_chain.BindingTargetInput(source_id="manual:guide#c03", quote_span="80℃")],
                    step_id="step-1",
                    priority="HIGH",
                ),
            ],
        )

    monkeypatch.setattr(nodes, "_invoke_logic_turn", fake_logic)

    out1 = nodes.assistant_reply_node(s)
    s1 = s.model_copy(update=out1)
    rev1 = nodes.rule_reviewer_node(s1)
    s1 = s1.model_copy(update=rev1)
    assert s1.session.turns[0].rule_review.status == "ALIGNED"
    assert s1.session.turns[0].rule_review.reviewer_model == "deterministic-format-guard"
    assert s1.session.turns[0].rule_review.flagged_node_ids == []

    # 校验传入模型的各类资料均已标好 source_id，且 prior_turns 不含任何内部锚点字段
    p1 = captured_payloads[0]
    assert p1["engineer_input_source_id"] == "turn:1:engineer"
    assert p1["data"]["measurements"][0]["source_id"] == "metric:overall:max_temp_de"
    assert p1["data"]["threshold_flags"][0]["source_id"] == "flag:BEARING_TEMP_DE_TRIP"
    assert p1["vision"]["findings"][0]["source_id"] == "vision:img-1:0"
    assert p1["manual"]["evidences"][0]["source_id"] == "manual:guide#c03"

    # 若人工构造格式缺损节点（泄漏 [N1] 或悬空 parent_id），确定性格式护栏必须标出存疑节点
    bad_turn = s1.session.turns[0].model_copy(
        update={
            "logic_chain": [
                s1.session.turns[0].logic_chain[0],
                s1.session.turns[0].logic_chain[1].model_copy(
                    update={"claim": "引用泄漏 [N1] 需复检", "parent_ids": ["N99"]}
                ),
            ]
        }
    )
    bad_state = s1.model_copy(update={"session": s1.session.model_copy(update={"turns": [bad_turn]})})
    bad_rev = nodes.rule_reviewer_node(bad_state)["session"].turns[-1].rule_review
    assert bad_rev.status == "CONFLICT_NOTED"
    assert bad_rev.flagged_node_ids == ["N2"]

    # 模拟第 2 轮进入 assistant_reply_node，校验送入模型的 prior_turns 键集合严格纯净
    s2 = s1.model_copy(
        update={
            "context": s1.context.model_copy(update={"user_query": "我已经停机并开始降温了，下一步测什么？"}),
            "engineer_text": EngineerTextState(status="RECORDED", text="我已经停机并开始降温了，下一步测什么？", summary="追问下一步"),
        }
    )
    nodes.assistant_reply_node(s2)
    assert len(captured_payloads) == 2
    prior = captured_payloads[1]["prior_turns"]
    assert len(prior) == 1
    assert set(prior[0].keys()) == {"turn_index", "engineer_input", "assistant_reply", "rule_review_status", "conflicts"}
    assert "metric:" not in prior[0]["assistant_reply"]


def test_submit_analysis_list_tool_single_round():
    class FakeBound:
        def invoke(self, messages):
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "batch_1",
                        "name": "SubmitAnalysisListTool",
                        "args": {
                            "lead_in": "驱动端温振异常已归纳：",
                            "nodes": [
                                {
                                    "node_id": "N1",
                                    "kind": "OBSERVATION",
                                    "claim": "驱动端最高温度 86.5℃。",
                                    "bindings": [{"source_id": "metric:overall:max_temp_de", "quote_span": "86.5"}],
                                },
                                {
                                    "node_id": "N2",
                                    "kind": "ACTION",
                                    "claim": "立即停机执行 LOTO 并冷却至 50℃ 以下。",
                                    "parent_ids": ["N1"],
                                    "bindings": [{"source_id": "manual:guide#c03", "quote_span": "50℃"}],
                                    "step_id": "step-1",
                                    "priority": "HIGH",
                                },
                            ],
                        },
                    }
                ],
                usage_metadata={"input_tokens": 120, "output_tokens": 60, "total_tokens": 180},
            )

    class FakeModel:
        def bind_tools(self, tools, tool_choice="auto"):
            return FakeBound()

    from langchain_core.messages import HumanMessage, SystemMessage

    calls = invoke_tool_loop_recorded(
        FakeModel(),
        [logic_chain.SubmitAnalysisListTool],
        [SystemMessage(content="sys"), HumanMessage(content="prompt")],
        label="assistant_turn_batch_test",
        model_name="fake-deepseek",
        prompt_version="vbatch",
        finalize_tool_name="SubmitAnalysisListTool",
        max_rounds=2,
    )
    assert len(calls) == 1
    draft = logic_chain.calls_to_logic_draft(calls)
    assert draft.lead_in == "驱动端温振异常已归纳："
    assert [n.node_id for n in draft.nodes] == ["N1", "N2"]


def test_invoke_tool_loop_recorded_collects_tool_calls_and_usage():
    class FakeBound:
        def __init__(self, responses):
            self._responses = responses

        def invoke(self, messages):
            # 确保上一轮的每个 tool_call 与 invalid_tool_call 都回填了 ToolMessage
            last_ai_idx = -1
            for idx, m in enumerate(messages):
                if isinstance(m, AIMessage) and (m.tool_calls or m.invalid_tool_calls):
                    last_ai_idx = idx
            if last_ai_idx >= 0:
                ai_m = messages[last_ai_idx]
                ids = {tc["id"] for tc in ai_m.tool_calls} | {
                    inv["id"] for inv in ai_m.invalid_tool_calls if inv.get("id")
                }
                replied = {m.tool_call_id for m in messages[last_ai_idx + 1:] if isinstance(m, ToolMessage)}
                assert ids == replied
            return self._responses.pop(0)

    responses = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "tc_1",
                    "name": "EmitLogicNodeTool",
                    "args": {"node_id": "N1", "kind": "OBSERVATION", "claim": "超温超振。", "bindings": []},
                },
                {
                    "id": "tc_2",
                    "name": "EmitLogicNodeTool",
                    "args": {"node_id": "N2", "kind": "ACTION", "claim": "执行 LOTO。", "parent_ids": ["N1"], "step_id": "step-1"},
                },
            ],
            invalid_tool_calls=[
                {
                    "id": "tc_invalid_1",
                    "name": "EmitLogicNodeTool",
                    "args": '{"node_id": "N3", "claim": "truncated',
                    "error": "json parse failed",
                }
            ],
            usage_metadata={"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
        ),
        AIMessage(
            content="",
            tool_calls=[
                {"id": "tc_3", "name": "FinalizeDiagnosisTurnTool", "args": {"lead_in": "核查逻辑如下："}}
            ],
            usage_metadata={"input_tokens": 60, "output_tokens": 12, "total_tokens": 72},
        ),
    ]

    class FakeModel:
        def bind_tools(self, tools, tool_choice="auto"):
            return FakeBound(responses)

    from langchain_core.messages import HumanMessage, SystemMessage

    calls = invoke_tool_loop_recorded(
        FakeModel(),
        [logic_chain.EmitLogicNodeTool, logic_chain.FinalizeDiagnosisTurnTool],
        [SystemMessage(content="sys"), HumanMessage(content="secret-human-text")],
        label="assistant_turn_test",
        model_name="fake-deepseek",
        prompt_version="vtest",
    )
    assert len(calls) == 3
    draft = logic_chain.calls_to_logic_draft(calls)
    assert draft.lead_in == "核查逻辑如下："
    assert len(draft.nodes) == 2

    with get_db_session() as session:
        rec = session.scalars(
            select(ExecutionRecord).where(ExecutionRecord.stage == "assistant_turn_test")
        ).all()[-1]
        assert "secret-human-text" not in rec.metadata_json
        assert '"total_tokens": 212' in rec.metadata_json


def test_write_state_archive_outputs_only_json_without_markdown(tmp_path: Path):
    s = _sample_rich_state()
    s = s.model_copy(update=nodes.archiver_node(s))
    out = write_state_archive(s, tmp_path / "session_item.md")
    assert out.suffix == ".json"
    assert out.is_file()
    assert not (tmp_path / "session_item.md").exists()
    restored = DiagnosisState.model_validate_json(out.read_text(encoding="utf-8"))
    assert restored.archive.archive_sha256 == s.archive.archive_sha256
