"""诊断逻辑链工具契约、上游可寻址目录、隐藏绑定解析与脱敏构建（Schema 5.0）。"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.schemas.state import (
    AnchorTargetKind,
    ConversationTurn,
    DiagnosisState,
    EvidenceKind,
    EvidenceRef,
    LogicBinding,
    LogicNode,
    LogicNodeKind,
    RepairStep,
)

METRIC_LABELS: dict[str, str] = {
    "max_temp_de": "驱动端最高轴承温度",
    "min_temp_de": "驱动端最低轴承温度",
    "avg_temp_de": "驱动端平均轴承温度",
    "slope_temp_de": "驱动端轴承温升斜率",
    "max_temp_nde": "非驱动端最高轴承温度",
    "min_temp_nde": "非驱动端最低轴承温度",
    "avg_temp_nde": "非驱动端平均轴承温度",
    "max_vib_de": "驱动端最高振动 RMS",
    "avg_vib_de": "驱动端平均振动 RMS",
    "max_vib_nde": "非驱动端最高振动 RMS",
    "avg_vib_nde": "非驱动端平均振动 RMS",
    "avg_flow": "平均输送流量",
    "min_flow": "最低输送流量",
    "max_flow": "最高输送流量",
    "cv_flow": "流量波动系数",
    "avg_press_out": "平均出口压力",
    "min_press_out": "最低出口压力",
    "max_press_out": "最高出口压力",
    "avg_press_in": "平均入口压力",
    "min_press_in": "最低入口压力",
    "max_press_in": "最高入口压力",
    "max_motor_current": "最高电机三相电流",
    "avg_motor_current": "平均电机三相电流",
    "duration_sec": "持续时长",
}


class BindingTargetInput(BaseModel):
    """单个逻辑节点指向前文或实测依据的绑定参数。"""

    source_id: str = Field(
        default="",
        description=(
            "上游可寻址目录 upstream_catalog 中的精确 source_id，"
            "例如 metric:overall:max_temp_de、flag:BEARING_TEMP_DE_TRIP、turn:1:engineer、manual:guide#c03、vision:img-1:0、segment:1。"
        ),
    )
    quote_span: str = Field(
        default="",
        description="被绑定条目中的精确原文子串或关键数值片段，用于前端点击跳转时高亮具体位置。",
    )


class EmitLogicNodeTool(BaseModel):
    """记录诊断逻辑链中的单个节点（观测、推断或处置建议），并将该声明程序化绑定到上游数据与文本。"""

    node_id: str = Field(default="", description="本轮顺序节点标识，如 N1、N2、N3（仅供程序串联，严禁写入 claim 文本）。")
    kind: Literal["OBSERVATION", "INFERENCE", "ACTION"] = Field(
        ...,
        description="逻辑阶段：OBSERVATION=现场或监测现象，INFERENCE=机理与故障分析，ACTION=可执行核查或维修措施。",
    )
    claim: str = Field(
        min_length=1,
        description="向现场工程师展示的单条纯净中文诊断或操作表述；严禁包含任何 source_id、N1 或方括号标签。",
    )
    parent_ids: list[str] = Field(
        default_factory=list,
        description="因果逻辑上直接承接的前序本轮节点编号列表，如 ['N1'] 或 ['N1', 'N2']。",
    )
    bindings: list[BindingTargetInput] = Field(
        default_factory=list,
        description="该条声明所依赖的实测指标、规则码、视觉发现、手册引文或前文原话绑定目标。",
    )
    step_id: str = Field(
        default="",
        description="当 kind=ACTION 且对应分步核查清单项时填写；若延续 existing_steps 请保留其原有 step_id（如 step-1）。",
    )
    priority: Literal["LOW", "MEDIUM", "HIGH"] = Field(
        default="MEDIUM",
        description="当 kind=ACTION 时指定动作优先级。",
    )


class FinalizeDiagnosisTurnTool(BaseModel):
    """完成本轮全部 EmitLogicNodeTool 逻辑节点记录后调用此工具收尾。"""

    lead_in: str = Field(
        default="",
        description="可选的一句简短开场回应（直接切入本轮诉求或核心结论提示）；严禁包含 source_id 或节点编号。",
    )


class SubmitAnalysisListTool(BaseModel):
    """一次性注入完整情况分析逻辑节点列表（单轮完成诊断逻辑链与出处绑定）。"""

    lead_in: str = Field(
        default="",
        description="可选的一句简短开场回应（直接切入本轮诉求或核心结论提示，不超过60字）；严禁包含 source_id 或节点编号。",
    )
    nodes: list[EmitLogicNodeTool] = Field(
        min_length=1,
        description="按 OBSERVATION → INFERENCE → ACTION 顺序排列的完整情况分析节点列表（2~4 条），每条必须绑定真实 source_id。",
    )


class AssistantLogicTurnDraft(BaseModel):
    """工具调用循环聚合产出的当轮逻辑链草稿。"""

    model_config = ConfigDict(extra="forbid")
    lead_in: str = ""
    nodes: list[EmitLogicNodeTool] = Field(default_factory=list)


@dataclass(frozen=True)
class CatalogEntry:
    """可被诊断逻辑节点程序化绑定的上游真实条目。"""

    source_id: str
    target_kind: AnchorTargetKind
    target_label: str
    ground_truth_text: str
    evidence_ref: EvidenceRef | None = None
    canonical_source_id: str = ""
    default_quote: str = ""


_PREFIX_BRACKET_RE = re.compile(
    r"[(\[（【][^)\]）】\n]*(?:metric:|segment:|flag:|alarm:|vision:|manual:|turn:\d+:|obs:\d+|step:)[^)\]）】\n]*[)\]）】]"
)
_NODE_TAG_RE = re.compile(r"[(\[（【]\s*N\d+(?:\s*[,，、]\s*N\d+)*\s*[)\]）】]")
_BARE_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:(?:metric|segment|flag|alarm|vision):[A-Za-z0-9_.:#-]+|manual:[A-Za-z0-9_.:#/-]+|turn:\d+:(?:engineer|assistant)|obs:\d+|step:step-\d+)"
)


def sanitize_visible_text(text: str, known_ids: Iterable[str] = ()) -> str:
    """剥离可能意外泄漏给用户或后续上下文的内部 source_id 与节点编号。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    cleaned = _PREFIX_BRACKET_RE.sub("", cleaned)
    cleaned = _NODE_TAG_RE.sub("", cleaned)
    cleaned = _BARE_PREFIX_RE.sub("", cleaned)
    for sid in sorted((s for s in known_ids if len(s) >= 5 and (":" in s or "#" in s)), key=len, reverse=True):
        cleaned = cleaned.replace(sid, "")
    cleaned = re.sub(r"[ \t]+([，。；：、！？])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def calls_to_logic_draft(calls: list[dict]) -> AssistantLogicTurnDraft:
    """将工具调用收集列表转换为 AssistantLogicTurnDraft（支持批量列表注入与旧式单条工具调用）。"""
    nodes: list[EmitLogicNodeTool] = []
    lead_in = ""
    for call in calls:
        name = str(call.get("name", ""))
        args = dict(call.get("args") or {})
        if name == "SubmitAnalysisListTool":
            lead_in = str(args.get("lead_in") or "").strip() or lead_in
            for raw_item in args.get("nodes") or []:
                if not isinstance(raw_item, dict):
                    continue
                if not str(raw_item.get("claim", "")).strip():
                    continue
                try:
                    nodes.append(EmitLogicNodeTool.model_validate(raw_item))
                except Exception:
                    continue
        elif name == "EmitLogicNodeTool":
            if not str(args.get("claim", "")).strip():
                continue
            try:
                nodes.append(EmitLogicNodeTool.model_validate(args))
            except Exception:
                continue
        elif name == "FinalizeDiagnosisTurnTool":
            lead_in = str(args.get("lead_in") or "").strip() or lead_in
    if not nodes:
        raise ValueError("模型未输出任何有效的诊断逻辑节点")
    return AssistantLogicTurnDraft(lead_in=lead_in, nodes=nodes)


def build_upstream_catalog(
    state: DiagnosisState,
    *,
    turn_index: int,
    engineer_input: str,
    existing_steps: list[RepairStep],
) -> dict[str, CatalogEntry]:
    """构建当前回合所有合法可寻址上游数据与文本条目。"""
    from rules import thresholds

    catalog: dict[str, CatalogEntry] = {}

    # 1. 历史回合文本（PRIOR_TURN）
    for t in state.session.turns:
        if t.engineer_input.strip():
            sid = f"turn:{t.turn_index}:engineer"
            catalog[sid] = CatalogEntry(
                source_id=sid,
                target_kind=AnchorTargetKind.PRIOR_TURN,
                target_label=f"第{t.turn_index}轮工程师输入",
                ground_truth_text=t.engineer_input.strip(),
            )
        if t.assistant_reply.strip():
            sid = f"turn:{t.turn_index}:assistant"
            catalog[sid] = CatalogEntry(
                source_id=sid,
                target_kind=AnchorTargetKind.PRIOR_TURN,
                target_label=f"第{t.turn_index}轮助理答复",
                ground_truth_text=t.assistant_reply.strip(),
            )

    # 2. 本轮工程师现场输入（ENGINEER_TEXT）及现象别名 obs:*
    engine_ref = (
        EvidenceRef(kind=EvidenceKind.ENGINEER_TEXT, id="engineer_text", locator="context.user_query")
        if state.engineer_text.status == "RECORDED"
        else None
    )
    current_eng_sid = f"turn:{turn_index}:engineer"
    current_eng_text = engineer_input.strip()
    if current_eng_text:
        catalog[current_eng_sid] = CatalogEntry(
            source_id=current_eng_sid,
            target_kind=AnchorTargetKind.ENGINEER_TEXT,
            target_label=f"第{turn_index}轮现场输入",
            ground_truth_text=current_eng_text,
            evidence_ref=engine_ref,
        )
        for idx, obs in enumerate(state.engineer_text.observations):
            obs_text = (obs or "").strip()
            if obs_text:
                alias_sid = f"obs:{idx}"
                catalog[alias_sid] = CatalogEntry(
                    source_id=alias_sid,
                    target_kind=AnchorTargetKind.ENGINEER_TEXT,
                    target_label=f"第{turn_index}轮现场输入",
                    ground_truth_text=current_eng_text,
                    evidence_ref=engine_ref,
                    canonical_source_id=current_eng_sid,
                    default_quote=obs_text,
                )

    # 3. SCADA 指标（MEASUREMENT）
    for m in state.data.measurements:
        sid = f"metric:{m.segment}:{m.name}"
        cn_name = METRIC_LABELS.get(m.name, m.name)
        seg_label = (
            "全窗口"
            if m.segment == "overall"
            else f"分段{m.segment.split(':', 1)[1]}" if ":" in m.segment else m.segment
        )
        val_txt = f"{m.value:.4g}" if isinstance(m.value, float) else str(m.value)
        unit_txt = f" {m.unit}" if m.unit and m.unit != "count" else ""
        ref = (
            EvidenceRef(kind=EvidenceKind.MEASUREMENT, id=m.name, locator=f"data.measurements/{m.segment}")
            if m.segment == "overall"
            else None
        )
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.MEASUREMENT,
            target_label=f"{seg_label} {cn_name}",
            ground_truth_text=f"{cn_name}: {val_txt}{unit_txt}（{seg_label}）",
            evidence_ref=ref,
        )

    # 4. 时序分段（DATA_SEGMENT）
    for seg in state.data.segments:
        sid = f"segment:{seg.index}"
        hits = ", ".join(seg.rule_hits) if seg.rule_hits else "无"
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.DATA_SEGMENT,
            target_label=f"分段#{seg.index} [{seg.state}]",
            ground_truth_text=f"分段#{seg.index} 状态={seg.state} ({seg.start_time}~{seg.end_time}, {seg.data_points}点, 命中规则: {hits})",
        )

    # 5. 国标阈值规则码（THRESHOLD_FLAG）
    rule_catalog = getattr(thresholds, "RULE_CATALOG", {})
    for code in state.data.threshold_flags:
        sid = f"flag:{code}"
        desc = rule_catalog.get(code, code)
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.THRESHOLD_FLAG,
            target_label=f"规则 {code}",
            ground_truth_text=f"{code}: {desc}",
            evidence_ref=EvidenceRef(kind=EvidenceKind.THRESHOLD, id=code, locator="data.threshold_flags"),
        )

    # 6. ISA-5.1 现场报警码（ALARM）
    alarm_codes: list[str] = []
    for code in list(state.data.alarms.all or []) + list(state.data.alarms.effective or []):
        if code and code not in alarm_codes:
            alarm_codes.append(code)
    if state.context.alarm_code:
        for raw_code in state.context.alarm_code.split(";"):
            c = raw_code.strip()
            if c and c not in alarm_codes:
                alarm_codes.append(c)
    for code in alarm_codes:
        sid = f"alarm:{code}"
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.ALARM,
            target_label=f"报警 {code}",
            ground_truth_text=f"ISA-5.1 报警码 {code}",
        )

    # 7. 多模态视觉识别与缺陷发现（VISION_FINDING）
    for idx, f in enumerate(state.vision.findings):
        img_id = f.image_id or f"img-{idx + 1}"
        sid = f"vision:{img_id}:{idx}"
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.VISION_FINDING,
            target_label=f"照片 {img_id} {f.defect_type}({f.severity})",
            ground_truth_text=f"[{img_id}] {f.defect_type}（{f.severity}）@ {f.location}：{f.evidence}",
            evidence_ref=EvidenceRef(kind=EvidenceKind.VISION, id=img_id, locator=f.location or "pump_body"),
        )

    vision_summary = (state.vision.summary or "").strip()
    if state.vision.status != "NO_IMAGE" and vision_summary:
        refs = list(state.context.image_refs or [])
        if refs:
            blocks = [b.strip() for b in vision_summary.split("\n\n") if b.strip() and not b.strip().startswith("未核验汇总")]
            for idx, ref in enumerate(refs):
                sid = f"vision:{ref.image_id}"
                matched_block = blocks[idx] if idx < len(blocks) else vision_summary
                snippet = matched_block[:600] + ("…" if len(matched_block) > 600 else "")
                catalog[sid] = CatalogEntry(
                    source_id=sid,
                    target_kind=AnchorTargetKind.VISION_FINDING,
                    target_label=f"照片 {ref.image_id} 视觉识别",
                    ground_truth_text=snippet,
                    evidence_ref=EvidenceRef(kind=EvidenceKind.VISION, id=ref.image_id, locator=ref.uri or "upload"),
                )
        else:
            sid = "vision:summary"
            snippet = vision_summary[:600] + ("…" if len(vision_summary) > 600 else "")
            catalog[sid] = CatalogEntry(
                source_id=sid,
                target_kind=AnchorTargetKind.VISION_FINDING,
                target_label="现场图片视觉识别",
                ground_truth_text=snippet,
            )

    # 8. 手册规程引文（MANUAL_PASSAGE）
    for ev in state.manual.evidences:
        sid = f"manual:{ev.doc_id}#{ev.chunk_id}"
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.MANUAL_PASSAGE,
            target_label=f"指南 {ev.section or ev.doc_id}",
            ground_truth_text=f"【{ev.section}】{ev.quote}".strip(),
            evidence_ref=EvidenceRef(
                kind=EvidenceKind.MANUAL,
                id=f"{ev.doc_id}#{ev.chunk_id}",
                locator=ev.locator or ev.section,
            ),
        )

    # 9. 已有维修检查步骤（REPAIR_STEP）
    for step in existing_steps:
        sid = f"step:{step.step_id}"
        catalog[sid] = CatalogEntry(
            source_id=sid,
            target_kind=AnchorTargetKind.REPAIR_STEP,
            target_label=f"步骤 {step.step_id}",
            ground_truth_text=f"{step.step_id}（{'已完成' if step.completed else '待执行'}）：{step.instruction}",
            evidence_ref=step.source_ref,
        )

    return catalog


def serialize_catalog_for_prompt(catalog: dict[str, CatalogEntry]) -> list[dict]:
    """为本轮 AI 工具调用生成上游可寻址目录（仅本轮可见，不透传至下游或前端文本）。"""
    items: list[dict] = []
    for entry in catalog.values():
        if entry.canonical_source_id:
            continue
        preview = entry.ground_truth_text
        if len(preview) > 260:
            preview = preview[:260] + "…"
        items.append(
            {
                "source_id": entry.source_id,
                "target_kind": entry.target_kind.value,
                "label": entry.target_label,
                "content": preview,
            }
        )
    return items


def _find_entry_for_quote(quote_span: str, catalog: dict[str, CatalogEntry]) -> CatalogEntry | None:
    """当 source_id 缺失或失配时，尝试用精确子串在真实上游条目中反向锚定。"""
    if len(quote_span) < 2:
        return None
    priority_order = {
        AnchorTargetKind.ENGINEER_TEXT: 1,
        AnchorTargetKind.PRIOR_TURN: 2,
        AnchorTargetKind.MANUAL_PASSAGE: 3,
        AnchorTargetKind.VISION_FINDING: 4,
        AnchorTargetKind.THRESHOLD_FLAG: 5,
        AnchorTargetKind.MEASUREMENT: 6,
        AnchorTargetKind.DATA_SEGMENT: 7,
        AnchorTargetKind.ALARM: 8,
        AnchorTargetKind.REPAIR_STEP: 9,
    }
    candidates = [e for e in catalog.values() if not e.canonical_source_id]
    candidates.sort(key=lambda e: priority_order.get(e.target_kind, 99))
    for entry in candidates:
        if quote_span in entry.ground_truth_text:
            return entry
    return None


def _resolve_single_binding(
    raw: BindingTargetInput,
    catalog: dict[str, CatalogEntry],
) -> tuple[LogicBinding, CatalogEntry] | None:
    raw_sid = (raw.source_id or "").strip()
    raw_quote = (raw.quote_span or "").strip()

    entry = catalog.get(raw_sid) if raw_sid else None
    if entry is not None and entry.canonical_source_id:
        alias_quote = entry.default_quote
        target_entry = catalog.get(entry.canonical_source_id)
        if target_entry is None:
            return None
        entry = target_entry
        if not raw_quote:
            raw_quote = alias_quote

    if entry is None:
        entry = _find_entry_for_quote(raw_quote, catalog)
        if entry is None:
            return None

    char_start: int | None = None
    char_end: int | None = None
    quote_span = ""
    gt = entry.ground_truth_text
    if raw_quote:
        pos = gt.find(raw_quote)
        if pos >= 0:
            quote_span = raw_quote
            char_start = pos
            char_end = pos + len(raw_quote)
        else:
            quote_span = raw_quote[:80] if entry.target_kind == AnchorTargetKind.MEASUREMENT else gt[:60]
    else:
        quote_span = gt[:80] if len(gt) <= 80 else gt[:80]

    binding = LogicBinding(
        source_id=entry.source_id,
        target_kind=entry.target_kind,
        target_label=entry.target_label,
        quote_span=quote_span,
        char_start=char_start,
        char_end=char_end,
    )
    return binding, entry


def _merge_steps_from_actions(
    existing_steps: list[RepairStep],
    action_drafts: list[tuple[str, str, str, EvidenceRef | None, str]],
    *,
    turn_index: int,
) -> tuple[list[RepairStep], dict[str, str]]:
    """合并本轮 ACTION 节点生成/延续的维修步骤，保留已完成勾选项。"""
    if not action_drafts:
        return list(existing_steps), {}

    prev_by_id = {s.step_id: s for s in existing_steps}
    prev_by_text = {s.instruction.strip(): s for s in existing_steps}
    used_ids: set[str] = set()
    merged: list[RepairStep] = []
    node_to_step: dict[str, str] = {}

    incoming_ids = {(raw_sid or "").strip() for raw_sid, *_ in action_drafts if raw_sid and raw_sid.strip()}
    incoming_texts = {instr.strip() for _, instr, *_ in action_drafts if instr and instr.strip()}
    for prev_step in existing_steps:
        if prev_step.completed and prev_step.step_id not in incoming_ids and prev_step.instruction.strip() not in incoming_texts:
            used_ids.add(prev_step.step_id)
            merged.append(prev_step)

    for idx, (raw_sid, instruction, priority, source_ref, origin_nid) in enumerate(action_drafts[:8], 1):
        sid = raw_sid.strip() or f"step-{idx}"
        while sid in used_ids:
            sid = f"step-{len(merged) + idx}"
            if sid in used_ids:
                sid = f"{sid}-{origin_nid.lower()}"
        used_ids.add(sid)

        prev = prev_by_id.get(sid) or prev_by_text.get(instruction)
        merged.append(
            RepairStep(
                step_id=sid,
                instruction=instruction,
                priority=priority,  # type: ignore[arg-type]
                source_ref=source_ref,
                origin_turn_index=prev.origin_turn_index if prev else turn_index,
                origin_node_id=origin_nid,
                completed=prev.completed if prev else False,
                completed_at=prev.completed_at if prev else "",
            )
        )
        node_to_step[origin_nid] = sid

    return merged, node_to_step


def materialize_logic_turn(
    draft: AssistantLogicTurnDraft,
    catalog: dict[str, CatalogEntry],
    existing_steps: list[RepairStep],
    canonical_refs: dict[tuple[EvidenceKind, str], EvidenceRef],
    *,
    turn_index: int,
) -> tuple[str, list[LogicNode], str, list[EvidenceRef], list[RepairStep]]:
    """校验、清洗工具调用产出的逻辑链草稿，生成隐藏绑定与纯净自然语言回复。"""
    known_ids = list(catalog.keys())
    lead_in = sanitize_visible_text(draft.lead_in, known_ids)

    raw_nodes: list[LogicNode] = []
    seen_ids: set[str] = set()
    cited_map: dict[tuple[EvidenceKind, str], EvidenceRef] = {}
    action_drafts: list[tuple[str, str, str, EvidenceRef | None, str]] = []

    for raw_node in draft.nodes:
        clean_claim = sanitize_visible_text(raw_node.claim, known_ids)
        if not clean_claim:
            continue

        candidate_id = re.sub(r"\s+", "", raw_node.node_id or "").strip()
        if not candidate_id or candidate_id in seen_ids:
            candidate_id = f"N{len(raw_nodes) + 1}"
            while candidate_id in seen_ids:
                candidate_id = f"{candidate_id}_{len(raw_nodes) + 1}"

        valid_parents = [
            pid.strip()
            for pid in raw_node.parent_ids
            if pid and pid.strip() in seen_ids and pid.strip() != candidate_id
        ]
        seen_ids.add(candidate_id)

        resolved_bindings: list[LogicBinding] = []
        seen_binding_keys: set[tuple[str, str]] = set()
        first_valid_ref: EvidenceRef | None = None

        for b_in in raw_node.bindings:
            resolved = _resolve_single_binding(b_in, catalog)
            if resolved is None:
                continue
            binding, entry = resolved
            bkey = (binding.source_id, binding.quote_span)
            if bkey not in seen_binding_keys:
                seen_binding_keys.add(bkey)
                resolved_bindings.append(binding)
            if entry.evidence_ref is not None:
                canon = canonical_refs.get((entry.evidence_ref.kind, entry.evidence_ref.id), entry.evidence_ref)
                cited_map[(canon.kind, canon.id)] = canon
                if first_valid_ref is None:
                    first_valid_ref = canon

        node_kind = LogicNodeKind(raw_node.kind)
        if node_kind == LogicNodeKind.ACTION:
            action_drafts.append(
                (raw_node.step_id, clean_claim, raw_node.priority, first_valid_ref, candidate_id)
            )

        raw_nodes.append(
            LogicNode(
                node_id=candidate_id,
                kind=node_kind,
                claim=clean_claim,
                parent_ids=valid_parents,
                bindings=resolved_bindings,
            )
        )

    if not raw_nodes:
        raise ValueError("清洗后无可用逻辑节点")

    updated_steps, node_to_step = _merge_steps_from_actions(
        existing_steps, action_drafts, turn_index=turn_index
    )
    logic_chain = [
        node.model_copy(update={"linked_step_id": node_to_step[node.node_id]})
        if node.node_id in node_to_step
        else node
        for node in raw_nodes
    ]

    text_parts = ([lead_in] if lead_in else []) + [n.claim for n in logic_chain]
    assistant_reply = sanitize_visible_text("\n".join(text_parts), known_ids)
    return lead_in, logic_chain, assistant_reply, list(cited_map.values()), updated_steps


def build_fallback_logic_turn(
    state: DiagnosisState,
    catalog: dict[str, CatalogEntry],
    existing_steps: list[RepairStep],
    canonical_refs: dict[tuple[EvidenceKind, str], EvidenceRef],
    *,
    turn_index: int,
    engineer_input: str,
) -> tuple[str, list[LogicNode], str, list[EvidenceRef], list[RepairStep]]:
    """当大模型工具循环异常降级时，基于真实 State 构造带隐藏绑定的兜底逻辑链。"""
    draft_nodes: list[EmitLogicNodeTool] = []

    obs_bindings: list[BindingTargetInput] = []
    for flag in state.data.threshold_flags[:3]:
        sid = f"flag:{flag}"
        if sid in catalog:
            obs_bindings.append(BindingTargetInput(source_id=sid, quote_span=flag))
    if f"turn:{turn_index}:engineer" in catalog:
        obs_bindings.append(
            BindingTargetInput(source_id=f"turn:{turn_index}:engineer", quote_span=engineer_input[:40])
        )
    for idx, f in enumerate(state.vision.findings[:2]):
        sid = f"vision:{f.image_id}:{idx}"
        if sid in catalog:
            obs_bindings.append(BindingTargetInput(source_id=sid, quote_span=f.defect_type))
    if not state.vision.findings and state.vision.status != "NO_IMAGE" and state.vision.summary.strip():
        first_vid = f"vision:{state.context.image_refs[0].image_id}" if state.context.image_refs else "vision:summary"
        if first_vid in catalog:
            obs_bindings.append(BindingTargetInput(source_id=first_vid, quote_span=catalog[first_vid].ground_truth_text[:40]))

    vis_brief = ""
    if state.vision.status != "NO_IMAGE" and state.vision.summary.strip():
        first_line = next((ln.strip() for ln in state.vision.summary.splitlines() if ln.strip() and not ln.strip().startswith("[图")), "")
        if first_line:
            vis_brief = f"；已收到现场图片（{first_line[:80]}）"

    obs_text = (
        f"本轮记录现场输入：{engineer_input[:120]}{vis_brief}"
        if not state.data.threshold_flags
        else f"现场输入与时序触发规则：{'、'.join(state.data.threshold_flags)}{vis_brief}。"
    )
    draft_nodes.append(
        EmitLogicNodeTool(
            node_id="N1",
            kind="OBSERVATION",
            claim=obs_text,
            bindings=obs_bindings,
        )
    )

    inf_bindings: list[BindingTargetInput] = []
    for ev in state.manual.evidences[:2]:
        sid = f"manual:{ev.doc_id}#{ev.chunk_id}"
        if sid in catalog:
            inf_bindings.append(BindingTargetInput(source_id=sid, quote_span=ev.quote[:40]))
    inf_text = (
        state.reasoning.summary
        or state.manual.mechanism
        or "当前模型调用降级，已汇总硬性指标与指南机理供现场核查参考。"
    )
    draft_nodes.append(
        EmitLogicNodeTool(
            node_id="N2",
            kind="INFERENCE",
            claim=f"诊断参考摘要：{inf_text}",
            parent_ids=["N1"],
            bindings=inf_bindings,
        )
    )

    if existing_steps:
        for s in existing_steps[:3]:
            act_bindings = [BindingTargetInput(source_id=f"step:{s.step_id}", quote_span=s.step_id)]
            draft_nodes.append(
                EmitLogicNodeTool(
                    node_id=f"N{len(draft_nodes) + 1}",
                    kind="ACTION",
                    claim=s.instruction,
                    parent_ids=["N2"],
                    bindings=act_bindings,
                    step_id=s.step_id,
                    priority=s.priority,
                )
            )
    else:
        draft_nodes.append(
            EmitLogicNodeTool(
                node_id="N3",
                kind="ACTION",
                claim="请先落实硬性安全提醒（停机、LOTO 与隔离泄压），再逐项核对现场参数。",
                parent_ids=["N2"],
                step_id="step-1",
                priority="HIGH",
            )
        )

    return materialize_logic_turn(
        AssistantLogicTurnDraft(
            lead_in="当前模型接口临时降级，已生成带原始依据绑定的参考逻辑链。",
            nodes=draft_nodes,
        ),
        catalog,
        existing_steps,
        canonical_refs,
        turn_index=turn_index,
    )


def build_logic_chain_audit(turn: ConversationTurn, catalog: dict[str, CatalogEntry]) -> list[dict]:
    """为独立 AI 规则复审节点构造逻辑节点与真实上游依据对照表。"""
    audit_items: list[dict] = []
    for node in turn.logic_chain:
        bound_sources = []
        for b in node.bindings:
            entry = catalog.get(b.source_id)
            gt_raw = entry.ground_truth_text if entry else b.quote_span
            bound_sources.append(
                {
                    "source_id": b.source_id,
                    "label": b.target_label or (entry.target_label if entry else b.source_id),
                    "quote_span": b.quote_span,
                    "ground_truth": gt_raw[:260] + ("…" if len(gt_raw) > 260 else ""),
                }
            )
        audit_items.append(
            {
                "node_id": node.node_id,
                "kind": node.kind.value,
                "claim": node.claim,
                "parent_ids": node.parent_ids,
                "bound_sources": bound_sources,
            }
        )
    return audit_items


__all__ = [
    "AssistantLogicTurnDraft",
    "BindingTargetInput",
    "CatalogEntry",
    "EmitLogicNodeTool",
    "FinalizeDiagnosisTurnTool",
    "METRIC_LABELS",
    "SubmitAnalysisListTool",
    "_BARE_PREFIX_RE",
    "_NODE_TAG_RE",
    "_PREFIX_BRACKET_RE",
    "build_fallback_logic_turn",
    "build_logic_chain_audit",
    "build_upstream_catalog",
    "calls_to_logic_draft",
    "materialize_logic_turn",
    "sanitize_visible_text",
    "serialize_catalog_for_prompt",
]
