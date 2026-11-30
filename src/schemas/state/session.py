"""连续排障会话、诊断逻辑链隐藏绑定与独立 AI 规则复审状态（Schema 5.0）。"""

from __future__ import annotations

from enum import Enum
from typing import Literal, TypeAlias

from pydantic import Field

from .common import AlertSeverity, EvidenceRef, StateModel

RuleReviewStatus: TypeAlias = Literal["ALIGNED", "CONFLICT_NOTED", "SKIPPED", "DEGRADED"]


class AnchorTargetKind(str, Enum):
    """逻辑节点绑定的上游真实数据与文本目标分类。"""

    ENGINEER_TEXT = "engineer_text"
    PRIOR_TURN = "prior_turn"
    MEASUREMENT = "measurement"
    DATA_SEGMENT = "data_segment"
    THRESHOLD_FLAG = "threshold_flag"
    ALARM = "alarm"
    VISION_FINDING = "vision_finding"
    MANUAL_PASSAGE = "manual_passage"
    REPAIR_STEP = "repair_step"


class LogicNodeKind(str, Enum):
    """单条诊断逻辑节点的推理阶段分类。"""

    OBSERVATION = "OBSERVATION"
    INFERENCE = "INFERENCE"
    ACTION = "ACTION"


class LogicBinding(StateModel):
    """单条逻辑节点与上游实测指标、规则码、引文或前文原话之间的隐藏程序绑定。"""

    source_id: str = Field(min_length=1)
    target_kind: AnchorTargetKind
    target_label: str = ""
    quote_span: str = ""
    char_start: int | None = None
    char_end: int | None = None


class LogicNode(StateModel):
    """由 AI 工具调用生成的单条逻辑链诊断声明及其程序化证据绑定。"""

    node_id: str = Field(min_length=1)
    kind: LogicNodeKind = LogicNodeKind.INFERENCE
    claim: str = Field(min_length=1)
    parent_ids: list[str] = Field(default_factory=list)
    bindings: list[LogicBinding] = Field(default_factory=list)
    linked_step_id: str = ""


class RuleReviewResult(StateModel):
    """独立 AI 依据硬性安全规范与阈值对当轮逻辑链与回复的复审意见。"""

    status: RuleReviewStatus = "SKIPPED"
    reviewer_model: str = ""
    conflicts_with_hard_rules: list[str] = Field(default_factory=list)
    flagged_node_ids: list[str] = Field(default_factory=list)
    review_notes: list[str] = Field(default_factory=list)


class RepairStep(StateModel):
    """会话存档内可由工程师分步勾选核对的排障/维修步骤。"""

    step_id: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    priority: Literal["LOW", "MEDIUM", "HIGH"] = "MEDIUM"
    source_ref: EvidenceRef | None = None
    origin_turn_index: int = 1
    origin_node_id: str = ""
    completed: bool = False
    completed_at: str = ""


class ConversationTurn(StateModel):
    """单次会话存档内一轮完整的工程师输入、可追溯逻辑链回复与规则复审记录。"""

    turn_index: int = Field(ge=1)
    created_at: str = ""
    engineer_input: str = ""
    checked_step_ids: list[str] = Field(default_factory=list)
    telemetry_window: str = ""
    added_image_ids: list[str] = Field(default_factory=list)
    lead_in: str = ""
    logic_chain: list[LogicNode] = Field(default_factory=list)
    assistant_reply: str = ""
    cited_refs: list[EvidenceRef] = Field(default_factory=list)
    rule_review: RuleReviewResult = Field(default_factory=RuleReviewResult)
    alert_severity: AlertSeverity = AlertSeverity.NONE


class SessionState(StateModel):
    """连续排障多轮问答与分步维修存档追踪容器。"""

    turn_count: int = 0
    repair_steps: list[RepairStep] = Field(default_factory=list)
    turns: list[ConversationTurn] = Field(default_factory=list)


__all__ = [
    "AnchorTargetKind",
    "ConversationTurn",
    "LogicBinding",
    "LogicNode",
    "LogicNodeKind",
    "RepairStep",
    "RuleReviewResult",
    "RuleReviewStatus",
    "SessionState",
]
