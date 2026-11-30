"""CentriPump-PHM 智能诊断主图十一个节点的编排实现（Schema 5.0）。

十一节点流水线（安全校验紧接 data 模块后运行）：
    START → start_node → [engineer_text, (data → safety_notice), vision] → evidence_merge
          → manual → [reasoner] → assistant_reply → rule_reviewer → archiver → END

契约边界：
1. 每个节点受 ``@node_output`` 白名单保护，只能写入自身归属的顶层 State 分区。
2. ``safety_notice`` 紧跟 ``data`` 仅提取并报告最紧急的时序越限指标；``assistant_reply`` 通过批量工具生成
   ``logic_chain``，``rule_reviewer`` 执行格式护栏校验，``archiver`` 计算结构化存档指纹。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re

from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel, ConfigDict, Field

from rules.safety_notice import build_safety_notice, merge_review_conflict_into_alert
from src.core.logger import get_logger
from src.orchestrator.logic_chain import (
    AssistantLogicTurnDraft,
    EmitLogicNodeTool,
    FinalizeDiagnosisTurnTool,
    SubmitAnalysisListTool,
    _BARE_PREFIX_RE,
    _NODE_TAG_RE,
    _PREFIX_BRACKET_RE,
    build_fallback_logic_turn,
    build_logic_chain_audit,
    build_upstream_catalog,
    calls_to_logic_draft,
    materialize_logic_turn,
    serialize_catalog_for_prompt,
)
from src.schemas.state import (
    ArchiveState,
    Confidence,
    ConversationTurn,
    DataQuality,
    DataState,
    DiagnosisState,
    EngineerTextState,
    EvidenceKind,
    EvidenceRef,
    EvidenceSource,
    FailureMode,
    FailureModeProposal,
    Hypothesis,
    LogicNodeKind,
    ManualState,
    ManualSynthesis,
    ReasoningState,
    RepairStep,
    RuleReviewResult,
    TelemetryRef,
    VisionState,
    node_output,
)
from src.utils.llm_errors import FatalSystemError, raise_if_fatal

logger = get_logger(__name__)


@node_output("start_node")
def start_node(state: DiagnosisState) -> dict:
    """校验任务身份，将已填写的时间规范化为 UTC naive；双端皆空时保留为空以支持纯问答。"""
    ctx = state.context
    if not ctx.trace_id.strip() or not ctx.device_id.strip():
        raise ValueError("trace_id 和 device_id 不能为空白")

    def parse(value: str) -> datetime:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc).replace(tzinfo=None) if result.tzinfo else result

    raw_start = ctx.start_time.strip()
    raw_end = ctx.end_time.strip()
    if not raw_start and not raw_end:
        return {"context": ctx.model_copy(update={"start_time": "", "end_time": ""})}

    start = parse(raw_start) if raw_start else None
    end = parse(raw_end) if raw_end else None
    start = start or (end - timedelta(minutes=30))
    end = end or (start + timedelta(minutes=30))
    if start >= end:
        raise ValueError("诊断时间窗口起点必须早于终点")
    return {"context": ctx.model_copy(update={"start_time": start.isoformat(), "end_time": end.isoformat()})}


class TextExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    observations: list[str] = Field(default_factory=list, description="原文中可逐字找到的现象摘录")
    requests: list[str] = Field(default_factory=list)


class ReasoningDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal: FailureModeProposal
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    insufficient_evidence: bool


class RuleReviewDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    has_conflict: bool = False
    conflicts_with_hard_rules: list[str] = Field(default_factory=list)
    flagged_node_ids: list[str] = Field(default_factory=list)
    review_notes: list[str] = Field(default_factory=list)


def _structured(schema, prompt_name: str, payload: dict):
    from src.utils.llm_client import invoke_structured

    return invoke_structured(schema, prompt_name, payload)


def _review_structured(schema, prompt_name: str, payload: dict):
    from src.utils.llm_client import invoke_review_structured

    return invoke_review_structured(schema, prompt_name, payload)


def _invoke_logic_turn(payload: dict) -> AssistantLogicTurnDraft:
    from src.utils.llm_client import invoke_tool_loop

    calls = invoke_tool_loop(
        [SubmitAnalysisListTool],
        "assistant_turn",
        payload,
        finalize_tool_name="SubmitAnalysisListTool",
        max_rounds=2,
    )
    return calls_to_logic_draft(calls)


def _workflow(state: DiagnosisState, step: str, issue: str = "", refs=None):
    updates: dict = {}
    if issue:
        updates["degraded_steps"] = sorted(set(state.workflow.degraded_steps + [step]))
        updates["issues"] = list(dict.fromkeys(state.workflow.issues + [f"{step}: {issue}"]))
    if refs:
        existing = {(ref.kind, ref.id): ref for ref in state.workflow.evidence_refs}
        existing.update({(ref.kind, ref.id): ref for ref in refs})
        updates["evidence_refs"] = list(existing.values())
    return state.workflow.model_copy(update=updates)


_REQUEST_HINTS = (
    "？",
    "?",
    "请",
    "怎么",
    "如何",
    "能否",
    "能不能",
    "是否",
    "排查",
    "建议",
    "指导",
    "帮我",
    "帮忙",
    "为什么",
    "多少",
    "什么情况",
    "需要",
)


@node_output("engineer_text")
def engineer_text_node(state: DiagnosisState) -> dict:
    """确定性现场文本切分（不调用大模型）：提取原样子句现象与诉求清单。"""
    if state.engineer_text.status != "PENDING":
        return {"engineer_text": state.engineer_text}
    query = state.context.user_query.strip()
    if not query:
        return {"engineer_text": EngineerTextState(status="EMPTY", summary="未提供现场描述")}

    # 剥离 [附件 ...] 尾注块以免附件全文混入现场描述切片
    core_text = re.split(r"\n?\[附件\s+[^\]]+\]", query, maxsplit=1)[0].strip() or query

    raw_clauses = [seg.strip() for seg in re.split(r"[。！？!?；;\r\n]+", core_text) if seg.strip()]
    if len(raw_clauses) <= 1 and len(core_text) > 18 and re.search(r"[，,]", core_text):
        sub_clauses = [seg.strip() for seg in re.split(r"[，,]+", core_text) if len(seg.strip()) >= 2]
        if len(sub_clauses) > 1:
            raw_clauses = sub_clauses

    # 保证所有 observations 均可在 query 原文逐字命中，避免与任何上游约束冲突
    observations = list(dict.fromkeys(seg for seg in raw_clauses if seg in query))[:8]
    if not observations:
        observations = [core_text if core_text in query else query]

    requests = list(
        dict.fromkeys(seg for seg in raw_clauses if seg in query and any(h in seg for h in _REQUEST_HINTS))
    )[:4]
    summary = core_text if len(core_text) <= 160 else core_text[:160] + "…"
    return {
        "engineer_text": EngineerTextState(
            status="RECORDED",
            text=query,
            summary=summary,
            observations=observations,
            requests=requests,
        )
    }


@node_output("data")
def data_node(state: DiagnosisState) -> dict:
    """拉取 SCADA 时序数据，完成确定性统计与大模型现象语义化；无时间窗时直接跳过而不降级。"""
    ctx = state.context
    device_id = (ctx.device_id or "").strip()

    if getattr(state.data.quality, "status", None) != "PENDING":
        logger.info(
            "复用已有时序结果: 质量=%s, 触发规则数=%d",
            state.data.quality.status,
            len(state.data.threshold_flags),
        )
        return {"data": state.data}

    start_time = (ctx.start_time or "").strip()
    end_time = (ctx.end_time or "").strip()

    if not (start_time and end_time):
        telemetry_ref = TelemetryRef(
            source=ctx.telemetry_uri or "sqlite.scada_telemetry",
            trace_id=ctx.trace_id,
            device_id=device_id,
            start_time="",
            end_time="",
        )
        quality = DataQuality(
            status="EMPTY",
            total_points=0,
            reason="未指定时间窗口，本次按问答模式处理",
        )
        return {"data": DataState(telemetry_ref=telemetry_ref, quality=quality, semantic_status="SKIPPED")}

    if not device_id:
        telemetry_ref = TelemetryRef(
            source=ctx.telemetry_uri or "sqlite.scada_telemetry",
            trace_id=ctx.trace_id,
            device_id="",
            start_time=start_time,
            end_time=end_time,
        )
        quality = DataQuality(
            status="EMPTY",
            total_points=0,
            reason="无设备码：未提供设备编号，跳过时序数据分析",
        )
        return {"data": DataState(telemetry_ref=telemetry_ref, quality=quality, semantic_status="SKIPPED")}

    logger.info("时序数据分析开始: 设备=%s, 时间窗口=%s ~ %s", device_id, start_time, end_time)

    try:
        from src.sub_agents.data_agent.data_graph import run_data_agent

        result = run_data_agent(state)
    except (GraphBubbleUp, FatalSystemError):
        raise
    except Exception as exc:
        raise_if_fatal(exc)
        logger.exception("时序数据分析失败: %s", exc)
        telemetry_ref = TelemetryRef(
            source=ctx.telemetry_uri or "sqlite.scada_telemetry",
            trace_id=ctx.trace_id,
            device_id=device_id,
            start_time=start_time,
            end_time=end_time,
        )
        quality = DataQuality(
            status="FAILED",
            total_points=0,
            reason=f"时序数据处理异常: {type(exc).__name__}",
        )
        return {"data": DataState(telemetry_ref=telemetry_ref, quality=quality, semantic_status="SKIPPED")}

    data = result.get("data")
    if data:
        logger.info(
            "时序数据分析完成: 质量状态=%s, 触发规则数=%d, 现象描述数=%d",
            getattr(data.quality, "status", "UNKNOWN"),
            len(data.threshold_flags or []),
            len(data.descriptions or []),
        )
    return result


@node_output("vision")
def vision_node(state: DiagnosisState) -> dict:
    """现场图片多模态特征识别；支持在多轮会话中追加新图片并增量合并前序观测。"""
    if getattr(state.vision, "status", None) != "PENDING":
        return {"vision": state.vision}

    image_refs = list(state.context.image_refs or [])
    if not image_refs:
        return {
            "vision": VisionState(
                status="NO_IMAGE",
                findings=[],
                summary="无图片：未提供现场图片，跳过视觉分析",
            )
        }

    prior_findings = list(state.vision.findings or [])
    prior_artifacts = list(state.vision.artifact_ids or [])
    prior_failed = list(state.vision.failed_images or [])
    prior_summary = state.vision.summary if not state.vision.summary.startswith("无图片：") else ""

    if prior_artifacts and len(prior_artifacts) < len(image_refs):
        pending_refs = image_refs[len(prior_artifacts):]
    elif not prior_artifacts and (prior_findings or prior_failed):
        seen_ids = {f.image_id for f in prior_findings} | set(prior_failed)
        pending_refs = [ref for ref in image_refs if ref.image_id not in seen_ids]
    else:
        pending_refs = image_refs

    if not pending_refs:
        combined_status = "DEFECT_FOUND" if prior_findings else ("FAILED" if prior_failed else "NO_DEFECT")
        return {"vision": state.vision.model_copy(update={"status": combined_status})}

    logger.info("检测到 %d 张待分析图片（总计 %d 张），开始多模态视觉分析", len(pending_refs), len(image_refs))
    try:
        from src.schemas.state import VisionAgentState, VisionRequest
        from src.sub_agents.vision_agent.vision_nodes import vision_node as run_vision_agent
        from src.utils.execution_store import invocation_id

        request = VisionRequest(
            trace_id=state.context.trace_id,
            invocation_id=invocation_id(state.context.trace_id, "vision"),
            device_id=state.context.device_id,
            alarm_code=state.context.alarm_code,
            image_refs=[ref.model_copy(deep=True) for ref in pending_refs],
        )
        raw_out = run_vision_agent(VisionAgentState(request=request))
        new_vision = raw_out.get("vision")
        if new_vision is None:
            raise ValueError("视觉子图未返回 VisionState")
    except (GraphBubbleUp, FatalSystemError):
        raise
    except Exception as exc:
        raise_if_fatal(exc)
        logger.exception("视觉分析失败: %s", exc)
        failed_ids = list(dict.fromkeys(prior_failed + [ref.image_id for ref in pending_refs]))
        if prior_findings or prior_artifacts:
            merged_summary = "\n\n".join(
                p for p in (prior_summary, f"新增图片分析异常: {type(exc).__name__}") if p
            )
            return {
                "vision": VisionState(
                    status="DEFECT_FOUND" if prior_findings else "NO_DEFECT",
                    findings=prior_findings,
                    summary=merged_summary,
                    failed_images=failed_ids,
                    artifact_ids=prior_artifacts,
                )
            }
        return {
            "vision": VisionState(
                status="FAILED",
                findings=[],
                summary=f"视觉分析异常降级: {type(exc).__name__}",
                failed_images=failed_ids,
            )
        }

    merged_findings_map = {
        (f.image_id, f.defect_type, f.location, f.evidence): f
        for f in prior_findings + list(new_vision.findings or [])
    }
    merged_findings = list(merged_findings_map.values())
    merged_artifacts = list(dict.fromkeys(prior_artifacts + list(new_vision.artifact_ids or [])))
    succeeded_ids = {ref.image_id for ref in pending_refs} - set(new_vision.failed_images or [])
    merged_failed = [
        img_id
        for img_id in dict.fromkeys(prior_failed + list(new_vision.failed_images or []))
        if img_id not in succeeded_ids
    ]
    merged_summary = "\n\n".join(p for p in (prior_summary, new_vision.summary or "") if p.strip())
    if merged_findings:
        combined_status = "DEFECT_FOUND"
    elif new_vision.status == "FAILED" and not prior_artifacts:
        combined_status = "FAILED"
    else:
        combined_status = "NO_DEFECT"

    merged_vision = VisionState(
        status=combined_status,
        findings=merged_findings,
        summary=merged_summary,
        failed_images=merged_failed,
        artifact_ids=merged_artifacts,
    )
    logger.info("视觉分析完成: 状态=%s, 累计检出缺陷数=%d", merged_vision.status, len(merged_vision.findings))
    return {"vision": merged_vision}


def _collect_evidence(state: DiagnosisState):
    refs, sources = [], []
    if state.engineer_text.status == "RECORDED":
        sources.append(EvidenceSource.ENGINEER_TEXT)
        refs.append(EvidenceRef(kind=EvidenceKind.ENGINEER_TEXT, id="engineer_text", locator="context.user_query"))
    if state.data.quality.status in ("OK", "PARTIAL"):
        sources.append(EvidenceSource.DATA)
        refs.extend(
            EvidenceRef(kind=EvidenceKind.THRESHOLD, id=code, locator="data.threshold_flags")
            for code in state.data.threshold_flags
        )
        refs.extend(
            EvidenceRef(kind=EvidenceKind.MEASUREMENT, id=m.name, locator=f"data.measurements/{m.segment}")
            for m in state.data.measurements
            if m.segment == "overall"
        )
    if state.vision.status in ("DEFECT_FOUND", "NO_DEFECT"):
        sources.append(EvidenceSource.VISION)
        refs.extend(
            EvidenceRef(kind=EvidenceKind.VISION, id=ref.image_id, locator=ref.uri)
            for ref in state.context.image_refs
            if ref.image_id not in state.vision.failed_images
        )
    return refs, sources


@node_output("evidence_merge")
def evidence_merge_node(state: DiagnosisState) -> dict:
    refs, sources = _collect_evidence(state)
    issues = []
    if state.engineer_text.status == "FAILED":
        issues.append("engineer_text: " + state.engineer_text.error)
    if state.data.quality.status in ("FAILED", "PARTIAL"):
        issues.append("data: " + state.data.quality.reason)
    if state.data.semantic_status == "FAILED":
        issues.append("data_summary: " + state.data.semantic_error)
    if state.vision.status == "FAILED" or state.vision.failed_images:
        issues.append("vision: " + state.vision.summary)
    summary_payload: dict[str, object] = {"data_status": state.data.quality.status}
    if state.engineer_text.summary.strip():
        summary_payload["engineer"] = state.engineer_text.summary.strip()
    if state.data.threshold_flags:
        summary_payload["flags"] = state.data.threshold_flags
    if state.data.descriptions:
        summary_payload["descriptions"] = [d.description for d in state.data.descriptions]
    if state.vision.status in ("DEFECT_FOUND", "NO_DEFECT") and state.vision.summary.strip():
        summary_payload["vision"] = state.vision.summary.strip()
    summary = json.dumps(summary_payload, ensure_ascii=False)
    workflow = state.workflow.model_copy(
        update={
            "evidence_sources": sources,
            "evidence_refs": refs,
            "evidence_summary": summary,
            "issues": list(dict.fromkeys(issues)),
            "degraded_steps": sorted({i.split(":", 1)[0] for i in issues}),
        }
    )
    return {"workflow": workflow}


@node_output("manual")
def manual_node(state: DiagnosisState) -> dict:
    prior_evidences = list(state.manual.evidences or [])
    if state.manual.status != "PENDING":
        manual = state.manual
    elif not state.workflow.evidence_sources and not state.context.user_query.strip():
        manual = ManualState(status="NO_HIT", generation_status="SKIPPED", error="全要素输入为空，跳过手册检索")
    else:
        from src.sub_agents.manual_agent import run_manual_pipeline

        manual = run_manual_pipeline(state)
        if prior_evidences:
            seen = {(e.doc_id, e.chunk_id) for e in manual.evidences}
            merged_evidences = (
                list(manual.evidences)
                + [e for e in prior_evidences if (e.doc_id, e.chunk_id) not in seen]
            )[:6]
            manual = manual.model_copy(update={"evidences": merged_evidences})

    refs = [
        EvidenceRef(kind=EvidenceKind.MANUAL, id=f"{e.doc_id}#{e.chunk_id}", locator=e.locator or e.section)
        for e in manual.evidences
    ]
    issue = manual.error if manual.status in ("FAILED", "NO_HIT") else ""
    if manual.degraded:
        issue = issue or "检索或规程提炼存在降级"
    workflow = _workflow(state, "manual", issue, refs)
    if (manual.status == "HIT" or manual.evidences) and refs:
        workflow = workflow.model_copy(
            update={"evidence_sources": list(dict.fromkeys(workflow.evidence_sources + [EvidenceSource.MANUAL]))}
        )
    return {"manual": manual, "workflow": workflow}


@node_output("reasoner")
def reasoner_node(state: DiagnosisState) -> dict:
    if state.reasoning.proposal is not None:
        return {"reasoning": state.reasoning}
    if not state.workflow.evidence_refs:
        return {
            "reasoning": ReasoningState(
                proposal=FailureModeProposal(
                    failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                    explanation="全要素输入为空，缺少可核验测量或现场证据",
                    confidence=Confidence.UNKNOWN,
                ),
                summary="全要素输入为空，缺少可核验测量或现场证据",
                insufficient_evidence=True,
            )
        }
    try:
        from rules import thresholds

        result = _structured(
            ReasoningDraft,
            "reasoner",
            {
                "evidence": state.workflow.evidence_summary[:1200],
                "measurements": [
                    {**m.model_dump(), "source_id": f"metric:{m.segment}:{m.name}"}
                    for m in state.data.measurements
                    if m.segment == "overall"
                ],
                "threshold_flags": [
                    {"source_id": f"flag:{code}", "code": code}
                    for code in (state.data.threshold_flags or [])
                ],
                "vision": {
                    "status": state.vision.status,
                    "summary": state.vision.summary[:600],
                    "images": [
                        {"source_id": f"vision:{ref.image_id}", "image_id": ref.image_id}
                        for ref in (state.context.image_refs or [])
                    ],
                    "findings": [
                        {**f.model_dump(), "source_id": f"vision:{f.image_id or f'img-{idx + 1}'}:{idx}"}
                        for idx, f in enumerate(state.vision.findings)
                    ],
                },
                "manual": {
                    "status": state.manual.status,
                    "evidences": [
                        {
                            "source_id": f"manual:{e.doc_id}#{e.chunk_id}",
                            "id": f"{e.doc_id}#{e.chunk_id}",
                            "section": e.section,
                            "locator": e.locator,
                            "quote": e.quote[:420],
                        }
                        for e in state.manual.evidences[:4]
                    ],
                },
                "allowed_refs": [ref.model_dump() for ref in state.workflow.evidence_refs],
                "issues": state.workflow.issues,
                "project_thresholds": {
                    name: value
                    for name, value in vars(thresholds).items()
                    if name.isupper() and isinstance(value, (float, int))
                },
                "rule_catalog": thresholds.RULE_CATALOG,
            },
        )
        allowed = {(r.kind, r.id) for r in state.workflow.evidence_refs}
        refs = result.proposal.support_refs + [
            r for h in result.hypotheses for r in h.support_refs + h.contradicting_refs
        ]
        if any((r.kind, r.id) not in allowed for r in refs):
            raise ValueError("归因引用了不存在的证据")
        canonical = {(r.kind, r.id): r for r in state.workflow.evidence_refs}
        result.proposal.support_refs = [canonical[(r.kind, r.id)] for r in result.proposal.support_refs]
        for hypothesis in result.hypotheses:
            hypothesis.support_refs = [canonical[(r.kind, r.id)] for r in hypothesis.support_refs]
            hypothesis.contradicting_refs = [canonical[(r.kind, r.id)] for r in hypothesis.contradicting_refs]
        if not result.proposal.support_refs and result.proposal.failure_mode != FailureMode.INSUFFICIENT_EVIDENCE:
            raise ValueError("故障提议缺少证据引用")
        kinds = {r.kind for r in refs}
        source_by_kind = {
            EvidenceKind.THRESHOLD: EvidenceSource.DATA,
            EvidenceKind.MEASUREMENT: EvidenceSource.DATA,
            EvidenceKind.MANUAL: EvidenceSource.MANUAL,
            EvidenceKind.VISION: EvidenceSource.VISION,
            EvidenceKind.ENGINEER_TEXT: EvidenceSource.ENGINEER_TEXT,
        }
        sources = list(dict.fromkeys(source_by_kind[k] for k in source_by_kind if k in kinds))
        has_objective = any(
            source in state.workflow.evidence_sources for source in (EvidenceSource.DATA, EvidenceSource.VISION)
        )
        insufficient = result.insufficient_evidence or not has_objective
        proposal = result.proposal
        if not has_objective and proposal.failure_mode != FailureMode.INSUFFICIENT_EVIDENCE:
            proposal = proposal.model_copy(update={"failure_mode": FailureMode.INSUFFICIENT_EVIDENCE})
        reasoning = ReasoningState(
            proposal=proposal,
            hypotheses=result.hypotheses,
            evidence_sources=sources,
            summary=proposal.explanation,
            insufficient_evidence=insufficient,
            conflicts=result.conflicts,
            limitations=result.limitations,
        )
        return {"reasoning": reasoning}
    except (GraphBubbleUp, FatalSystemError):
        raise
    except Exception as exc:
        raise_if_fatal(exc)
        logger.exception("综合归因失败")
        return {
            "reasoning": ReasoningState(
                proposal=FailureModeProposal(
                    failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                    explanation="综合归因失败，须复核证据",
                    confidence=Confidence.UNKNOWN,
                ),
                summary="综合归因失败，须复核证据",
                insufficient_evidence=True,
                error=type(exc).__name__,
            ),
            "workflow": _workflow(state, "reasoner", type(exc).__name__),
        }


@node_output("safety_notice")
def safety_notice_node(state: DiagnosisState) -> dict:
    """紧跟时序数据模块运行，单纯提取并报告最紧急的时序越限指标（零大模型调用）。"""
    alert = build_safety_notice(state.data)
    if state.data.quality.status in ("OK", "PARTIAL"):
        logger.info(
            "时序紧急指标校验完成: 级别=%s, 紧急弹窗=%s, 指标数=%d",
            alert.severity.value,
            alert.popup_required,
            len(alert.hard_triggers),
        )
    return {"alert": alert}


@node_output("assistant_reply")
def assistant_reply_node(state: DiagnosisState) -> dict:
    """通过工具调用构建带隐藏程序绑定的诊断逻辑链与维修清单（上下文和用户不可见内部锚点）。"""
    canonical = {(ref.kind, ref.id): ref for ref in state.workflow.evidence_refs}
    engineer_input = (
        state.context.user_query.strip()
        or state.engineer_text.summary.strip()
        or "请给出当前工况核查与分步排障参考建议。"
    )
    turn_index = len(state.session.turns) + 1

    existing_steps = list(state.session.repair_steps or [])
    if not existing_steps and state.manual.actions:
        existing_steps = [
            RepairStep(
                step_id=f"step-{idx}",
                instruction=act.action,
                priority=act.priority,
                source_ref=canonical.get((act.source_ref.kind, act.source_ref.id)),
                origin_turn_index=turn_index,
            )
            for idx, act in enumerate(state.manual.actions, 1)
            if act.action.strip()
        ]

    catalog = build_upstream_catalog(
        state,
        turn_index=turn_index,
        engineer_input=engineer_input,
        existing_steps=existing_steps,
    )

    has_reasoning = state.reasoning.proposal is not None
    payload = {
        "device_id": state.context.device_id,
        "time_window": (
            f"{state.context.start_time} ~ {state.context.end_time}"
            if state.context.start_time and state.context.end_time
            else "未限定时间窗口（问答/巡检模式）"
        ),
        "engineer_input": engineer_input,
        "engineer_input_source_id": f"turn:{turn_index}:engineer",
        "upstream_catalog": serialize_catalog_for_prompt(catalog),
        "data": {
            "quality": state.data.quality.status,
            "measurements": [
                {**m.model_dump(), "source_id": f"metric:{m.segment}:{m.name}"}
                for m in state.data.measurements
                if m.segment == "overall"
            ],
            "threshold_flags": [
                {"source_id": f"flag:{code}", "code": code}
                for code in (state.data.threshold_flags or [])
            ],
            "descriptions": [d.model_dump() for d in state.data.descriptions],
        },
        "reasoning": (
            {
                "skipped": False,
                "summary": state.reasoning.summary,
                "failure_mode": state.reasoning.failure_mode.value if state.reasoning.failure_mode else "UNKNOWN",
                "insufficient_evidence": state.reasoning.insufficient_evidence,
                "conflicts": state.reasoning.conflicts,
                "limitations": state.reasoning.limitations,
            }
            if has_reasoning
            else {
                "skipped": True,
                "summary": "本轮无实测时序数据且无视觉缺陷，已走规程直答/边界核查短链跳过故障归因。",
                "failure_mode": "SKIPPED_QA_PATH",
                "insufficient_evidence": True,
                "conflicts": [],
                "limitations": [],
            }
        ),
        "vision": {
            "status": state.vision.status,
            "image_count": len(state.context.image_refs or []),
            "summary": state.vision.summary[:500],
            "images": [
                {"source_id": f"vision:{ref.image_id}", "image_id": ref.image_id}
                for ref in (state.context.image_refs or [])
            ],
            "findings": [
                {**f.model_dump(), "source_id": f"vision:{f.image_id or f'img-{idx + 1}'}:{idx}"}
                for idx, f in enumerate(state.vision.findings)
            ],
        },
        "manual": {
            "status": state.manual.status,
            "evidences": [
                {
                    "source_id": f"manual:{e.doc_id}#{e.chunk_id}",
                    "id": f"{e.doc_id}#{e.chunk_id}",
                    "section": e.section,
                    "locator": e.locator,
                    "quote": e.quote[:420],
                }
                for e in state.manual.evidences[:4]
            ],
        },
        "alert": state.alert.model_dump(),
        "existing_steps": [
            {**s.model_dump(), "source_id": f"step:{s.step_id}"}
            for s in existing_steps
        ],
        "prior_turns": [
            {
                "turn_index": t.turn_index,
                "engineer_input": t.engineer_input,
                "assistant_reply": t.assistant_reply[:300],
                "rule_review_status": t.rule_review.status,
                "conflicts": t.rule_review.conflicts_with_hard_rules,
            }
            for t in state.session.turns[-4:]
        ],
    }

    workflow = state.workflow

    try:
        draft = _invoke_logic_turn(payload)
        lead_in, logic_chain, reply_text, cited_refs, updated_steps = materialize_logic_turn(
            draft,
            catalog,
            existing_steps,
            canonical,
            turn_index=turn_index,
        )
    except (GraphBubbleUp, FatalSystemError):
        raise
    except Exception as exc:
        raise_if_fatal(exc)
        logger.exception("连续排障助理逻辑链工具生成降级: %s", exc)
        lead_in, logic_chain, reply_text, cited_refs, updated_steps = build_fallback_logic_turn(
            state,
            catalog,
            existing_steps,
            canonical,
            turn_index=turn_index,
            engineer_input=engineer_input,
        )
        workflow = _workflow(state, "assistant_reply", type(exc).__name__)

    prior_image_ids = {iid for t in state.session.turns for iid in (t.added_image_ids or [])}
    turn_image_ids = [ref.image_id for ref in state.context.image_refs if ref.image_id not in prior_image_ids]

    turn = ConversationTurn(
        turn_index=turn_index,
        created_at=datetime.now().replace(microsecond=0).isoformat(),
        engineer_input=engineer_input,
        checked_step_ids=[s.step_id for s in updated_steps if s.completed],
        telemetry_window=(
            f"{state.context.start_time} ~ {state.context.end_time}"
            if state.context.start_time and state.context.end_time
            else ""
        ),
        added_image_ids=turn_image_ids,
        lead_in=lead_in,
        logic_chain=logic_chain,
        assistant_reply=reply_text,
        cited_refs=cited_refs,
        rule_review=RuleReviewResult(),
        alert_severity=state.alert.severity,
    )
    updated_session = state.session.model_copy(
        update={
            "turn_count": turn_index,
            "repair_steps": updated_steps,
            "turns": list(state.session.turns) + [turn],
        }
    )
    return {"session": updated_session, "workflow": workflow}


def _has_leaked_internal_tag(text: str) -> bool:
    raw = text or ""
    return bool(
        _PREFIX_BRACKET_RE.search(raw)
        or _NODE_TAG_RE.search(raw)
        or _BARE_PREFIX_RE.search(raw)
    )


@node_output("rule_reviewer")
def rule_reviewer_node(state: DiagnosisState) -> dict:
    """在回复交付前执行确定性格式完整性护栏校验（零大模型调用）：校验正文、逻辑链结构与引用绑定完整性。"""
    if not state.session.turns:
        return {"session": state.session, "alert": state.alert, "workflow": state.workflow}

    latest_turn = state.session.turns[-1]
    catalog = build_upstream_catalog(
        state,
        turn_index=latest_turn.turn_index,
        engineer_input=latest_turn.engineer_input,
        existing_steps=state.session.repair_steps,
    )
    valid_step_ids = {s.step_id for s in state.session.repair_steps}

    issues: list[str] = []
    flagged: list[str] = []

    if not (latest_turn.assistant_reply or "").strip():
        issues.append("答复正文为空")
    if _has_leaked_internal_tag(latest_turn.lead_in) or _has_leaked_internal_tag(latest_turn.assistant_reply):
        issues.append("可见答复文本中存在未剥离的内部标识或节点编号")

    if not latest_turn.logic_chain:
        issues.append("诊断逻辑链为空")
    else:
        seen_node_ids: set[str] = set()
        for node in latest_turn.logic_chain:
            nid = (node.node_id or "").strip()
            node_ok = True
            if not nid:
                issues.append("存在缺少 node_id 的逻辑节点")
                node_ok = False
            elif nid in seen_node_ids:
                issues.append(f"存在重复节点编号 {nid}")
                node_ok = False
            if not (node.claim or "").strip():
                issues.append(f"节点 {nid or '?'} 内容为空")
                node_ok = False
            elif _has_leaked_internal_tag(node.claim):
                issues.append(f"节点 {nid or '?'} 正文泄漏内部标识")
                node_ok = False

            bad_parents = [
                pid for pid in (node.parent_ids or [])
                if not pid or pid == nid or pid not in seen_node_ids
            ]
            if bad_parents:
                issues.append(f"节点 {nid or '?'} 引用了无效前序节点 {bad_parents}")
                node_ok = False

            for b in node.bindings or []:
                sid = (b.source_id or "").strip()
                if not sid or not (b.target_label or "").strip():
                    issues.append(f"节点 {nid or '?'} 存在缺少 source_id 或标签的绑定项")
                    node_ok = False
                elif catalog and sid not in catalog:
                    issues.append(f"节点 {nid or '?'} 绑定了不存在的上游标识 {sid}")
                    node_ok = False

            if node.kind == LogicNodeKind.ACTION and node.linked_step_id:
                if node.linked_step_id not in valid_step_ids:
                    issues.append(f"节点 {nid or '?'} 关联了不存在的步骤 {node.linked_step_id}")
                    node_ok = False

            if nid:
                seen_node_ids.add(nid)
                if not node_ok and nid not in flagged:
                    flagged.append(nid)

    has_issue = bool(issues)
    review_result = RuleReviewResult(
        status="CONFLICT_NOTED" if has_issue else "ALIGNED",
        reviewer_model="deterministic-format-guard",
        conflicts_with_hard_rules=list(dict.fromkeys(issues)),
        flagged_node_ids=flagged,
        review_notes=[
            "格式完整性护栏检出结构或字段异常，请核对标记项。"
            if has_issue
            else "格式完整性校验通过（答复正文、逻辑链结构与引用绑定完整）。"
        ],
    )

    updated_turn = latest_turn.model_copy(
        update={
            "rule_review": review_result,
            "alert_severity": state.alert.severity,
        }
    )
    updated_turns = list(state.session.turns[:-1]) + [updated_turn]
    updated_session = state.session.model_copy(update={"turns": updated_turns})
    return {"session": updated_session, "alert": state.alert, "workflow": state.workflow}


@node_output("archiver")
def archiver_node(state: DiagnosisState) -> dict:
    """汇总当前会话与全链路证据溯源链，计算结构化存档 SHA-256（不生成报告文本）。"""
    archived_at = datetime.now().replace(microsecond=0).isoformat()
    trace_id = state.context.trace_id
    device_id = state.context.device_id

    traceability: list[EvidenceRef] = list(state.workflow.evidence_refs)
    artifact_ids = [
        state.data.telemetry_ref.artifact_id,
        state.manual.retrieval_artifact_id,
    ] + state.vision.artifact_ids
    traceability.extend(
        EvidenceRef(kind=EvidenceKind.OTHER, id=ref, locator="SQLite diagnosis_artifacts")
        for ref in artifact_ids
        if ref
    )

    for flag in state.data.threshold_flags or []:
        traceability.append(
            EvidenceRef(
                kind=EvidenceKind.THRESHOLD,
                id=flag,
                locator=f"data.threshold_flags @ {state.context.start_time}~{state.context.end_time}",
            )
        )

    for idx, finding in enumerate(state.vision.findings or []):
        traceability.append(
            EvidenceRef(
                kind=EvidenceKind.VISION,
                id=finding.image_id or f"img_{idx}",
                locator=finding.location or "pump_body",
            )
        )

    for ev in state.manual.evidences or []:
        traceability.append(
            EvidenceRef(
                kind=EvidenceKind.MANUAL,
                id=f"{ev.doc_id}#{ev.chunk_id}",
                locator=ev.locator or ev.section,
            )
        )

    for turn in state.session.turns:
        traceability.extend(turn.cited_refs)

    if state.alert.alert_id:
        traceability.append(
            EvidenceRef(
                kind=EvidenceKind.RULE,
                id=f"alert:{state.alert.alert_id}",
                locator="rules/safety_notice.py",
            )
        )

    traceability = list({(r.kind, r.id): r for r in traceability}.values())
    payload = {
        "trace_id": trace_id,
        "device_id": device_id,
        "alert": state.alert.model_dump(),
        "session": {
            "turn_count": state.session.turn_count,
            "repair_steps": [s.model_dump() for s in state.session.repair_steps],
            "latest_turn": state.session.turns[-1].model_dump() if state.session.turns else None,
        },
        "traceability": [ref.model_dump() for ref in traceability],
    }
    archive_sha256 = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    archive_state = ArchiveState(
        archived_at=archived_at,
        archive_sha256=archive_sha256,
        traceability=traceability,
    )
    logger.info("会话结构化存档完成: trace_id=%s, 轮次=%d, 证据链条数=%d", trace_id, state.session.turn_count, len(traceability))
    return {"archive": archive_state}
