"""故障归因参考提议状态（由大模型基于白名单证据生成，仅供参考、非权威信源）。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .common import (
    Confidence,
    EvidenceRef,
    EvidenceSource,
    FailureMode,
    StateModel,
)


class Hypothesis(StateModel):
    """一条候选故障模式假设，包括被否定或证据不足的假设。"""

    failure_mode: FailureMode
    confidence: Confidence = Confidence.UNKNOWN
    support_refs: list[EvidenceRef] = Field(default_factory=list)
    contradicting_refs: list[EvidenceRef] = Field(default_factory=list)
    status: Literal["SUPPORTED", "INSUFFICIENT", "CONFLICTED"] = "INSUFFICIENT"
    explanation: str = ""


class FailureModeProposal(StateModel):
    """首选故障模式提议。"""

    failure_mode: FailureMode
    confidence: Confidence = Confidence.UNKNOWN
    support_refs: list[EvidenceRef] = Field(default_factory=list)
    explanation: str = ""


class ReasoningState(StateModel):
    """Reasoner 输出：只含大模型归因参考提议，不含硬性安全提醒。"""

    proposal: FailureModeProposal | None = None
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    evidence_sources: list[EvidenceSource] = Field(default_factory=list)
    summary: str = ""
    insufficient_evidence: bool = False
    conflicts: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    error: str = ""

    @property
    def failure_mode(self) -> FailureMode | None:
        return self.proposal.failure_mode if self.proposal else None

    @property
    def confidence(self) -> Confidence:
        return self.proposal.confidence if self.proposal else Confidence.UNKNOWN


__all__ = ["FailureModeProposal", "Hypothesis", "ReasoningState"]
