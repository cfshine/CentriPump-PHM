"""手册向量检索与规程提炼状态。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .common import EvidenceRef, ManualStatus, StateModel


class ManualEvidence(StateModel):
    """一条手册证据。只保存身份、短摘录与检索元数据，不保存整页正文。"""

    doc_id: str = ""
    chunk_id: str = ""
    section: str = ""
    page: int = 0
    quote: str = ""
    score: float = 0.0
    channel: Literal["DENSE", "BM25", "HYBRID"] = "DENSE"
    locator: str = ""
    rerank_score: float | None = None


class ProcedureRequirement(StateModel):
    """手册中的规程要求。"""

    requirement: str = ""
    source_ref: EvidenceRef


class RecommendedAction(StateModel):
    """基于手册证据提炼的参考处置建议；智能助理意见仅供参考。"""

    action: str = ""
    priority: Literal["LOW", "MEDIUM", "HIGH"] = "MEDIUM"
    source_ref: EvidenceRef


class ManualSynthesis(StateModel):
    """模型规程提炼输出，不含检索状态或安全裁决。"""

    mechanism: str
    requirements: list[ProcedureRequirement] = Field(default_factory=list)
    actions: list[RecommendedAction] = Field(default_factory=list)


class ManualState(StateModel):
    """Manual Agent 输出状态。"""

    status: ManualStatus = "PENDING"
    evidences: list[ManualEvidence] = Field(default_factory=list)
    mechanism: str = ""
    requirements: list[ProcedureRequirement] = Field(default_factory=list)
    actions: list[RecommendedAction] = Field(default_factory=list)
    error: str = ""
    query: str = ""
    sub_questions: list[str] = Field(default_factory=list)
    refused_queries: list[str] = Field(default_factory=list)
    retrieval_rounds: int = 0
    reranked: bool = False
    reviewed: bool = False
    degraded: bool = False
    generation_status: Literal["PENDING", "OK", "FAILED", "SKIPPED"] = "PENDING"
    embedding_model: str = ""
    reranker_model: str = ""
    retrieval_artifact_id: str = ""


__all__ = [
    "ManualEvidence",
    "ManualState",
    "ProcedureRequirement",
    "RecommendedAction",
    "ManualSynthesis",
]
