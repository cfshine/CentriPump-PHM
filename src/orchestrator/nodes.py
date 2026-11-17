"""
CentriPump-PHM 的 LangGraph 节点。

节点设计
--------
1. start_node节点
    更新:
        取消了原本的分流节点router_node, 数据实际情况交由各节点判断, 
        缺少必要参数, 无数据, 缺数据等状态同等记录
    功能:
        现在仅仅作为启动项, 比如日志的开始
"""

from datetime import datetime, timedelta, timezone
from langgraph.errors import GraphBubbleUp
import json
from pydantic import BaseModel, ConfigDict, Field

from src.schemas.state import (
    Confidence,
    DataQuality,
    DataState,
    DeliveryState,
    DiagnosisState,
    EngineerTextState,
    EvidenceKind,
    EvidenceRef,
    EvidenceSource,
    FailureMode,
    FailureModeProposal,
    Hypothesis,
    ManualEvidence,
    ManualState,
    ManualSynthesis,
    ProcedureRequirement,
    ReasoningState,
    RecommendedAction,
    TelemetryRef,
    VisionState,
    node_output,
)
from src.core.logger import get_logger


logger = get_logger(__name__)


# =============================================================================
# Step 1
# =============================================================================


@node_output("start_node")
def start_node(state: DiagnosisState) -> dict:
    """校验任务身份，将时间统一为 UTC naive，补齐缺失的一端。"""
    ctx = state.context
    if not ctx.trace_id.strip() or not ctx.device_id.strip():
        raise ValueError("trace_id 和 device_id 不能为空白")
    def parse(value):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc).replace(tzinfo=None) if result.tzinfo else result
    start = parse(ctx.start_time) if ctx.start_time.strip() else None
    end = parse(ctx.end_time) if ctx.end_time.strip() else None
    if start is None and end is None:
        end = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    start = start or end - timedelta(minutes=30)
    end = end or start + timedelta(minutes=30)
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


def _structured(schema, prompt_name: str, payload: dict):
    from src.utils.llm_client import invoke_structured
    return invoke_structured(schema, prompt_name, payload)


def _workflow(state, step: str, issue: str = "", refs=None):
    updates = {}
    if issue:
        updates["degraded_steps"] = sorted(set(state.workflow.degraded_steps + [step]))
        updates["issues"] = list(dict.fromkeys(state.workflow.issues + [f"{step}: {issue}"]))
    if refs:
        existing = {(ref.kind, ref.id): ref for ref in state.workflow.evidence_refs}
        existing.update({(ref.kind, ref.id): ref for ref in refs})
        updates["evidence_refs"] = list(existing.values())
    return state.workflow.model_copy(update=updates)


# =============================================================================
# Step 2
# =============================================================================


@node_output("engineer_text")
def engineer_text_node(state: DiagnosisState) -> dict:
    query = state.context.user_query.strip()
    if not query:
        return {"engineer_text": EngineerTextState(status="EMPTY", summary="未提供现场描述")}
    if state.context.analysis_mode == "offline":
        return {"engineer_text": EngineerTextState(status="RECORDED", text=query, summary=query,
                                                  observations=[query])}
    try:
        result = _structured(TextExtraction, "router", {"text": query})
        if not result.summary.strip() or any(item not in query for item in result.observations):
            raise ValueError("文本提炼包含无法在原文定位的现象")
        return {"engineer_text": EngineerTextState(status="RECORDED", text=query,
            summary=result.summary, observations=result.observations, requests=result.requests)}
    except GraphBubbleUp:
        raise
    except Exception as exc:
        logger.exception("工程师文本提炼失败")
        return {"engineer_text": EngineerTextState(status="FAILED", text=query, summary=query,
                                                   error=type(exc).__name__)}


# =============================================================================
# Step 3
# =============================================================================


@node_output("data")
def data_node(state: DiagnosisState) -> dict:
    """
    Step 3：时序数据分析。

    检测是否存在设备号与时间窗口：
    - 若不存在设备号：记录为无设备码 (EMPTY)，并决定跳过后续 SCADA 数据查询与分析；
    - 若时间窗口不存在：兜底使用当前时间往前半小时作为默认窗口；
    - 若设备号存在：调用 Data Agent 子图拉取 SCADA 时序数据并计算指标，回写 data 盒子。
    """
    ctx = state.context
    device_id = (ctx.device_id or "").strip()

    # 若已有分析结果（非 PENDING），直接复用，避免重复分析或覆盖外部输入
    if getattr(state.data.quality, "status", None) != "PENDING":
        logger.info(
            "已有时序数据分析结果，直接复用: 质量=%s, 触发规则数=%d",
            state.data.quality.status,
            len(state.data.threshold_flags),
        )
        return {"data": state.data}

    # 解析时间窗口（若缺失则兜底为当前时间往前半小时）
    start_time = (ctx.start_time or "").strip()
    end_time = (ctx.end_time or "").strip()
    if not (start_time and end_time):
        now = datetime.now().replace(microsecond=0)
        start_time = (now - timedelta(minutes=30)).isoformat()
        end_time = now.isoformat()
        logger.info("未提供时间窗口，使用默认时间窗口 (往前半小时): %s ~ %s", start_time, end_time)

    # 检测是否存在设备号
    if not device_id:
        logger.warning("未检测到设备号，记录为无设备码 (EMPTY)，跳过后续数据分析")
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
        return {
            "data": DataState(
                telemetry_ref=telemetry_ref,
                quality=quality,
            )
        }

    logger.info("时序数据分析开始: 设备=%s, 时间窗口=%s ~ %s", device_id, start_time, end_time)

    # 构造带有完整时间窗口的状态传入子图
    state_to_run = state
    if ctx.start_time != start_time or ctx.end_time != end_time:
        state_to_run = state.model_copy(
            update={"context": ctx.model_copy(update={"start_time": start_time, "end_time": end_time})}
        )

    try:
        # 延迟导入：本模块会被主图导入，而子 Agent 会连带初始化数据库及大模型客户端
        from src.sub_agents.data_agent.data_graph import run_data_agent

        result = run_data_agent(state_to_run)
    except GraphBubbleUp:
        raise
    except Exception as exc:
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
        return {
            "data": DataState(
                telemetry_ref=telemetry_ref,
                quality=quality,
                semantic_status="SKIPPED",
            )
        }

    data = result.get("data")
    if data:
        quality_status = getattr(data.quality, "status", "UNKNOWN")
        flags_count = len(data.threshold_flags) if data.threshold_flags else 0
        desc_count = len(data.descriptions) if data.descriptions else 0
        logger.info(
            "时序数据分析完成: 质量状态=%s, 触发规则数=%d, 现象描述数=%d",
            quality_status,
            flags_count,
            desc_count,
        )
    else:
        logger.info("时序数据分析完成 (无返回数据)")

    return result


@node_output("vision")
def vision_node(state: DiagnosisState) -> dict:
    """
    Step 3：现场图片故障特征分析。

    检测是否存在现场图片：
    - 若不存在图片：记录为无图片 (NO_IMAGE)，并决定跳过后续视觉大模型分析；
    - 若存在图片：调用 Vision Agent 逐图执行预处理、OCR 辅助与视觉大模型分析，回写 vision 盒子。
    """
    # 若已有视觉分析结果（非 PENDING），直接复用
    if getattr(state.vision, "status", None) != "PENDING":
        logger.info(
            "已有视觉分析结果，直接复用: 状态=%s, 缺陷数=%d",
            state.vision.status,
            len(state.vision.findings),
        )
        return {"vision": state.vision}

    image_refs = state.context.image_refs or []
    if not image_refs:
        logger.info("未检测到图片，记录为无图片 (NO_IMAGE)，跳过后续视觉分析")
        return {
            "vision": VisionState(
                status="NO_IMAGE",
                findings=[],
                summary="无图片：未提供现场图片，跳过视觉分析",
            )
        }

    logger.info("检测到 %d 张图片，开始视觉分析", len(image_refs))
    if state.context.analysis_mode == "offline":
        return {"vision": VisionState(status="FAILED", summary="离线模式未执行视觉模型",
                                      failed_images=[r.image_id for r in image_refs])}
    try:
        # 延迟导入：避免主图 import 本模块时连带初始化大模型客户端
        from src.sub_agents.vision_agent.vision_nodes import vision_node as run_vision_agent
        from src.schemas.state import VisionRequest, VisionAgentState
        from src.utils.execution_store import invocation_id
        request = VisionRequest(trace_id=state.context.trace_id,
            invocation_id=invocation_id(state.context.trace_id, "vision"),
            device_id=state.context.device_id, alarm_code=state.context.alarm_code,
            image_refs=[ref.model_copy(deep=True) for ref in state.context.image_refs])
        result = run_vision_agent(VisionAgentState(request=request))
    except GraphBubbleUp:
        raise
    except Exception as exc:
        logger.exception("视觉分析失败: %s", exc)
        return {
            "vision": VisionState(
                status="FAILED",
                findings=[],
                summary=f"视觉分析异常降级: {type(exc).__name__}",
                failed_images=[ref.image_id for ref in image_refs],
            )
        }

    vision = result.get("vision")
    if vision:
        findings_count = len(vision.findings) if vision.findings else 0
        logger.info(
            "视觉分析完成: 状态=%s, 检出缺陷数=%d",
            vision.status,
            findings_count,
        )
    else:
        logger.info("视觉分析完成 (无返回数据)")

    return result


def _collect_evidence(state: DiagnosisState):
    refs, sources = [], []
    if state.engineer_text.status == "RECORDED":
        sources.append(EvidenceSource.ENGINEER_TEXT)
        refs.append(EvidenceRef(kind=EvidenceKind.ENGINEER_TEXT, id="engineer_text", locator="context.user_query"))
    if state.data.quality.status in ("OK", "PARTIAL"):
        sources.append(EvidenceSource.DATA)
        refs.extend(EvidenceRef(kind=EvidenceKind.THRESHOLD, id=code, locator="data.threshold_flags")
                    for code in state.data.threshold_flags)
        refs.extend(EvidenceRef(kind=EvidenceKind.MEASUREMENT, id=m.name, locator=f"data.measurements/{m.segment}")
                    for m in state.data.measurements if m.segment == "overall")
    if state.vision.status in ("DEFECT_FOUND", "NO_DEFECT"):
        sources.append(EvidenceSource.VISION)
        refs.extend(EvidenceRef(kind=EvidenceKind.VISION, id=ref.image_id, locator=ref.uri)
                    for ref in state.context.image_refs if ref.image_id not in state.vision.failed_images)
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
    summary = json.dumps({"engineer": state.engineer_text.summary,
        "data_status": state.data.quality.status, "flags": state.data.threshold_flags,
        "descriptions": [d.description for d in state.data.descriptions],
        "vision": state.vision.summary}, ensure_ascii=False)
    workflow = state.workflow.model_copy(update={
        "evidence_sources": sources, "evidence_refs": refs, "evidence_summary": summary,
        "issues": list(dict.fromkeys(state.workflow.issues + issues)),
        "degraded_steps": sorted(set(state.workflow.degraded_steps + [i.split(":", 1)[0] for i in issues])),
    })
    return {"workflow": workflow}


@node_output("manual")
def manual_node(state: DiagnosisState) -> dict:
    if state.manual.status != "PENDING":
        manual = state.manual
    else:
        from src.sub_agents.manual_agent import run_manual_pipeline
        manual = run_manual_pipeline(state, synthesize=lambda payload: _structured(ManualSynthesis, "manual", payload))
    refs = [EvidenceRef(kind=EvidenceKind.MANUAL, id=f"{e.doc_id}#{e.chunk_id}",
                        locator=e.locator or e.section) for e in manual.evidences]
    issue = manual.error if manual.status in ("FAILED", "NO_HIT") else ""
    if manual.degraded:
        issue = issue or "检索或规程提炼存在降级"
    workflow = _workflow(state, "manual", issue, refs)
    if manual.status == "HIT" and refs:
        workflow = workflow.model_copy(update={"evidence_sources": list(dict.fromkeys(
            workflow.evidence_sources + [EvidenceSource.MANUAL]))})
    return {"manual": manual, "workflow": workflow}


FAILURE_MODE_LABELS: dict[FailureMode, str] = {
    FailureMode.NORMAL: "机组运行工况综合正常",
    FailureMode.BEARING_DEGRADATION: "驱动端轴承干摩擦或疲劳劣化",
    FailureMode.CAVITATION: "吸入管路阻力异常导致泵腔气蚀脱流",
    FailureMode.SEAL_LEAK: "机械密封动静环摩擦副失效泄漏",
    FailureMode.MOTOR_OVERLOAD: "电机过载或泵内机械卡阻",
    FailureMode.HYDRAULIC_IMBALANCE: "水力工况失衡",
    FailureMode.INSUFFICIENT_EVIDENCE: "缺乏足够现场数据支持明确归因",
    FailureMode.UNKNOWN: "尚未形成故障模式提议",
}


def _threshold_ref(code: str) -> EvidenceRef:
    """构造阈值规则码的统一证据引用。"""

    return EvidenceRef(
        kind=EvidenceKind.THRESHOLD,
        id=code,
        locator="rules/thresholds.py",
    )


def _vision_ref(finding, fallback_index: int = 0) -> EvidenceRef:
    """构造视觉发现的统一证据引用。"""

    return EvidenceRef(
        kind=EvidenceKind.VISION,
        id=finding.image_id or f"vision_finding_{fallback_index}",
        locator=finding.location or "pump_body",
    )


def _rule_reasoner_node(state: DiagnosisState) -> dict:
    """Step 5：综合多源证据，产出受控词表内的故障模式提议。"""

    logger.info("开始综合证据并推理归因")

    # 上游已给出提议时保留，避免重复推理覆盖外部结论
    if state.reasoning.proposal is not None:
        logger.info(
            "保留已有归因提议: 故障模式=%s, 置信度=%s",
            state.reasoning.proposal.failure_mode,
            state.reasoning.proposal.confidence,
        )
        return {}

    flags = set(state.data.threshold_flags or [])
    evidence_sources: list[EvidenceSource] = []
    conflicts: list[str] = []

    # 真实判定使用了哪些输入（与安全门禁的输入幻觉检查共用同一字段）
    if getattr(state.data.quality, "status", None) in ("OK", "PARTIAL") and (
        state.data.threshold_flags or state.data.measurements or state.data.descriptions
    ):
        evidence_sources.append(EvidenceSource.DATA)

    if getattr(state.vision, "status", None) in ("DEFECT_FOUND", "NO_DEFECT") and state.vision.findings:
        evidence_sources.append(EvidenceSource.VISION)

    if getattr(state.manual, "status", None) == "HIT" and state.manual.evidences:
        evidence_sources.append(EvidenceSource.MANUAL)

    if getattr(state.engineer_text, "status", None) == "RECORDED" and state.engineer_text.text.strip():
        evidence_sources.append(EvidenceSource.ENGINEER_TEXT)

    hypotheses: list[Hypothesis] = []
    failure_mode = FailureMode.NORMAL
    confidence = Confidence.LOW
    support_refs: list[EvidenceRef] = []

    bearing_crit = {
        "BEARING_TEMP_DE_TRIP",
        "BEARING_TEMP_DE_WARN",
        "BEARING_TEMP_DE_RAMP_SHARP",
        "VIB_DE_TRIP",
        "VIB_DE_WARN",
    }
    if flags.intersection(bearing_crit):
        failure_mode = FailureMode.BEARING_DEGRADATION
        confidence = Confidence.HIGH if len(evidence_sources) >= 2 else Confidence.MEDIUM
        hit_flags = sorted(flags.intersection(bearing_crit))
        support_refs = [_threshold_ref(code) for code in hit_flags] or [
            _threshold_ref("BEARING_TEMP_DE_WARN")
        ]
        hypotheses.append(
            Hypothesis(
                failure_mode=FailureMode.BEARING_DEGRADATION,
                confidence=confidence,
                support_refs=support_refs,
                status="SUPPORTED",
                explanation="驱动端轴承润滑失效或疲劳剥落，温升与振动同时超过判据。",
            )
        )
    elif flags.intersection({"PRESS_IN_TRIP", "PRESS_IN_LOW", "CV_UNSTABLE"}):
        failure_mode = FailureMode.CAVITATION
        confidence = Confidence.HIGH if len(evidence_sources) >= 2 else Confidence.MEDIUM
        hit_flags = sorted(flags.intersection({"PRESS_IN_TRIP", "PRESS_IN_LOW", "CV_UNSTABLE"}))
        support_refs = [_threshold_ref(code) for code in hit_flags]
        hypotheses.append(
            Hypothesis(
                failure_mode=FailureMode.CAVITATION,
                confidence=confidence,
                support_refs=support_refs,
                status="SUPPORTED",
                explanation="入口吸入绝对压力不足，介质发生汽蚀与流态失稳。",
            )
        )
    elif any(f.defect_type.upper() == "LEAK" for f in state.vision.findings):
        failure_mode = FailureMode.SEAL_LEAK
        confidence = Confidence.HIGH
        leak_findings = [f for f in state.vision.findings if f.defect_type.upper() == "LEAK"]
        support_refs = [_vision_ref(finding, idx) for idx, finding in enumerate(leak_findings)]
        hypotheses.append(
            Hypothesis(
                failure_mode=FailureMode.SEAL_LEAK,
                confidence=confidence,
                support_refs=support_refs,
                status="SUPPORTED",
                explanation="机械密封端面贴合失效导致连续淌漏。",
            )
        )
    elif not evidence_sources:
        failure_mode = FailureMode.INSUFFICIENT_EVIDENCE
        confidence = Confidence.UNKNOWN
    else:
        failure_mode = FailureMode.NORMAL
        confidence = Confidence.MEDIUM

    # 检查跨模态冲突
    if flags.intersection({"BEARING_TEMP_DE_TRIP", "VIB_DE_TRIP"}) and getattr(
        state.vision, "status", None
    ) == "NO_DEFECT":
        conflicts.append("SCADA 时序触发红线停机阈值，但现场拍摄图片判定无明显机械缺陷。")

    source_text = ", ".join(source.value for source in evidence_sources) or "无有效输入"
    summary = f"综合【{source_text}】得出初步判断：{FAILURE_MODE_LABELS[failure_mode]}。"
    if failure_mode == FailureMode.INSUFFICIENT_EVIDENCE:
        summary = FAILURE_MODE_LABELS[FailureMode.INSUFFICIENT_EVIDENCE] + "。"
    elif failure_mode == FailureMode.NORMAL:
        summary = f"综合【{source_text}】，未见明显恶化异常，各项参数在允许波动范围内。"

    proposal = FailureModeProposal(
        failure_mode=failure_mode,
        confidence=confidence,
        support_refs=support_refs,
        explanation=summary,
    )
    reasoning_state = ReasoningState(
        proposal=proposal,
        hypotheses=hypotheses,
        evidence_sources=evidence_sources,
        summary=summary,
        insufficient_evidence=(
            not evidence_sources
            or failure_mode == FailureMode.INSUFFICIENT_EVIDENCE
            or getattr(state.data.quality, "status", None) == "EMPTY"
        ),
        conflicts=conflicts,
    )
    logger.info(
        "综合归因完成: 故障模式=%s, 置信度=%s, 证据源=%s",
        failure_mode.value,
        confidence.value,
        source_text,
    )
    return {"reasoning": reasoning_state}


@node_output("reasoner")
def reasoner_node(state: DiagnosisState) -> dict:
    if state.reasoning.proposal is not None:
        return {"reasoning": state.reasoning}
    if state.context.analysis_mode == "offline":
        result = _rule_reasoner_node(state)
        reasoning = result["reasoning"]
        if not any(source in state.workflow.evidence_sources for source in (EvidenceSource.DATA, EvidenceSource.VISION)):
            reasoning = reasoning.model_copy(update={"insufficient_evidence": True,
                "proposal": FailureModeProposal(failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                    explanation="缺少可核验测量或视觉证据", confidence=Confidence.UNKNOWN)})
        return {"reasoning": reasoning}
    try:
        from rules import thresholds
        result = _structured(ReasoningDraft, "reasoner", {
            "evidence": state.workflow.evidence_summary,
            "measurements": [m.model_dump() for m in state.data.measurements if m.segment == "overall"],
            "vision": state.vision.model_dump(), "manual": state.manual.model_dump(),
            "allowed_refs": [ref.model_dump() for ref in state.workflow.evidence_refs],
            "issues": state.workflow.issues,
            "project_thresholds": {name: value for name, value in vars(thresholds).items()
                if name.isupper() and isinstance(value, (float, int))},
            "rule_catalog": thresholds.RULE_CATALOG,
        })
        allowed = {(r.kind, r.id) for r in state.workflow.evidence_refs}
        refs = result.proposal.support_refs + [r for h in result.hypotheses for r in h.support_refs + h.contradicting_refs]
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
        source_by_kind = {EvidenceKind.THRESHOLD: EvidenceSource.DATA, EvidenceKind.MEASUREMENT: EvidenceSource.DATA,
                          EvidenceKind.MANUAL: EvidenceSource.MANUAL, EvidenceKind.VISION: EvidenceSource.VISION,
                          EvidenceKind.ENGINEER_TEXT: EvidenceSource.ENGINEER_TEXT}
        sources = list(dict.fromkeys(source_by_kind[k] for k in source_by_kind if k in kinds))
        reasoning = ReasoningState(proposal=result.proposal, hypotheses=result.hypotheses,
            evidence_sources=sources, summary=result.proposal.explanation,
            insufficient_evidence=result.insufficient_evidence, conflicts=result.conflicts, method="llm")
        reasoning = reasoning.model_copy(update={"limitations": result.limitations})
        return {"reasoning": reasoning}
    except GraphBubbleUp:
        raise
    except Exception as exc:
        logger.exception("综合归因失败")
        return {"reasoning": ReasoningState(
            proposal=FailureModeProposal(failure_mode=FailureMode.INSUFFICIENT_EVIDENCE,
                explanation="综合归因失败，须复核证据", confidence=Confidence.UNKNOWN),
            insufficient_evidence=True, method="llm", error=type(exc).__name__),
            "workflow": _workflow(state, "reasoner", type(exc).__name__)}


# =============================================================================
# Safety Guard
# =============================================================================


@node_output("safety_guard")
def safety_guard_node(state: DiagnosisState) -> dict:
    """
    Step 6：执行确定性的 RAM 风险和安全门禁卡点与分流。

    这里禁止直接让 LLM 决定：
        safety.decision
        safety.risk_level

    严格使用 rules/safety_guard.py 与 rules/ram_matrix.json 的确定性逻辑产生最终结果。
    """
    from rules.safety_guard import SafetyGuardEngine

    logger.info("开始执行确定性安全门禁评判")
    engine = SafetyGuardEngine.get_instance()

    safety_state = engine.evaluate(state)
    logger.info(
        "安全门禁裁决完成: 决策=%s, 风险等级=%s, 故障模式=%s, 规则版本=%s, 输入哈希=%s",
        safety_state.decision.value,
        safety_state.risk_level.value,
        safety_state.failure_mode.value,
        safety_state.rule_version,
        safety_state.input_hash[:12],
    )
    if safety_state.rule_hits:
        logger.warning("安全门禁触发规则代码: %s", safety_state.rule_hits)

    # 依据门禁决策对检修建议实施安全动作防护与覆盖
    protected_actions = engine.apply_action_protection(state, safety_state)
    updated_manual = state.manual.model_copy(update={"actions": protected_actions})

    return {
        "safety": safety_state,
        "manual": updated_manual,
    }


# =============================================================================
# Reporter
# =============================================================================


@node_output("reporter")
def reporter_node(state: DiagnosisState) -> dict:
    """Step 7：基于安全门禁的已确认结论生成工单交付信息。"""

    import hashlib
    import json

    if state.safety.verdict is None:
        raise ValueError("缺少安全裁决，拒绝交付")
    decision = state.safety.decision
    logger.info("开始生成诊断报告，当前安全决策分流=%s", decision.value)

    diagnosed_at = datetime.now().replace(microsecond=0).isoformat()
    trace_id = state.context.trace_id
    device_id = state.context.device_id

    # 构建统一证据链
    traceability: list[EvidenceRef] = list(state.workflow.evidence_refs)
    artifact_ids = [state.data.telemetry_ref.artifact_id, state.manual.retrieval_artifact_id] + state.vision.artifact_ids
    traceability.extend(EvidenceRef(kind=EvidenceKind.OTHER, id=ref, locator="SQLite diagnosis_artifacts")
                        for ref in artifact_ids if ref)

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

    for rule in state.safety.rule_hits or []:
        traceability.append(
            EvidenceRef(
                kind=EvidenceKind.RULE,
                id=rule,
                locator="rules/safety_guard.py",
            )
        )

    traceability = list({(r.kind, r.id): r for r in traceability}.values())
    # 工单内容哈希：覆盖裁决、受保护动作与证据链
    payload = {
        "trace_id": trace_id,
        "device_id": device_id,
        "verdict": state.safety.verdict.model_dump() if state.safety.verdict else None,
        "actions": [a.model_dump() for a in state.manual.actions],
        "traceability": [ref.model_dump() for ref in traceability],
    }
    report_sha256 = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    dispatch_type = {
        "BLOCK": "emergency_shutdown",
        "INSUFFICIENT_DATA": "resurvey_checklist",
        "MANUAL_REVIEW": "manual_review_draft",
        "PASS": "closed_loop_order",
    }.get(decision.value, "general_order")

    report_uri = f"dispatch://{dispatch_type}/{device_id}/{trace_id}?sha256={report_sha256}"

    delivery_state = DeliveryState(
        diagnosed_at=diagnosed_at,
        report_sha256=report_sha256,
        report_uri=report_uri,
        traceability=traceability,
        dispatch_type=dispatch_type,
        summary=f"{state.safety.failure_mode.value} / {decision.value} / {state.safety.risk_level.value}",
        action_items=[a.action for a in state.manual.actions],
    )
    logger.info("诊断报告交付完成: URI=%s, 证据链条数=%d", report_uri, len(traceability))
    return {"delivery": delivery_state}

