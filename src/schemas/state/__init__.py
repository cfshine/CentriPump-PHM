"""CentriPump-PHM 的 State 契约包（Schema 5.0）。

按 Agent 与阶段职责拆分文件，本模块统一导出公共契约：

    context.py        诊断上下文
    engineer_text.py  工程师现场文本
    data.py           SCADA 时序统计与阈值规则
    vision.py         视觉缺陷分析
    manual.py         手册向量检索与规程提炼
    reasoning.py      LLM 归因参考提议
    alert.py          硬性安全提醒与高危弹窗契约
    session.py        连续排障会话、诊断逻辑链绑定与独立规则复审
    archive.py        结构化会话存档元数据与 SHA-256 校验链
    workflow.py       流程元数据与证据白名单
    diagnosis.py      全局 DiagnosisState 与构造入口
    validation.py     节点输出白名单与 checkpoint serde 校验
"""

from .alert import DEFAULT_REFERENCE_DISCLAIMER, AlertState
from .archive import ArchiveState
from .common import (
    AlertSeverity,
    Confidence,
    DataStatus,
    EngineerTextStatus,
    EvidenceKind,
    EvidenceRef,
    EvidenceSource,
    FailureMode,
    ManualStatus,
    Measurement,
    StateModel,
    StepStatus,
    VisionStatus,
    find_measurement,
)
from .context import ContextState, ImageRef
from .data import (
    AlarmState,
    DataDescription,
    DataQuality,
    DataSegment,
    DataState,
    DescriptionKind,
    TelemetryRef,
)
from .diagnosis import DiagnosisState, create_initial_state
from .engineer_text import EngineerTextState
from .manual import (
    ManualEvidence,
    ManualState,
    ManualSynthesis,
    ProcedureRequirement,
    RecommendedAction,
)
from .reasoning import FailureModeProposal, Hypothesis, ReasoningState
from .session import (
    AnchorTargetKind,
    ConversationTurn,
    LogicBinding,
    LogicNode,
    LogicNodeKind,
    RepairStep,
    RuleReviewResult,
    RuleReviewStatus,
    SessionState,
)
from .validation import (
    NODE_OUTPUT_WHITELIST,
    assert_serde_roundtrip,
    get_checkpoint_serde,
    node_output,
    validate_node_update,
)
from .vision import VisionFinding, VisionState, confidence_from_score
from .workflow import WorkflowState

__all__ = [
    # 基础
    "AlarmState",
    "AlertSeverity",
    "AlertState",
    "AnchorTargetKind",
    "ArchiveState",
    "Confidence",
    "ContextState",
    "ConversationTurn",
    "DEFAULT_REFERENCE_DISCLAIMER",
    "DataDescription",
    "DataQuality",
    "DataSegment",
    "DataState",
    "DataStatus",
    "DescriptionKind",
    "DiagnosisState",
    "EngineerTextState",
    "EngineerTextStatus",
    "EvidenceKind",
    "EvidenceRef",
    "EvidenceSource",
    "FailureMode",
    "FailureModeProposal",
    "Hypothesis",
    "ImageRef",
    "LogicBinding",
    "LogicNode",
    "LogicNodeKind",
    "ManualEvidence",
    "ManualState",
    "ManualSynthesis",
    "ManualStatus",
    "Measurement",
    "NODE_OUTPUT_WHITELIST",
    "ProcedureRequirement",
    "ReasoningState",
    "RecommendedAction",
    "RepairStep",
    "RuleReviewResult",
    "RuleReviewStatus",
    "SessionState",
    "StateModel",
    "StepStatus",
    "TelemetryRef",
    "VisionFinding",
    "VisionState",
    "VisionStatus",
    "WorkflowState",
    "assert_serde_roundtrip",
    "confidence_from_score",
    "create_initial_state",
    "find_measurement",
    "get_checkpoint_serde",
    "node_output",
    "validate_node_update",
]

from .agents import (
    DataAgentInput,
    DataAgentOutput,
    DataAgentState,
    DataRequest,
    ManualAgentInput,
    ManualAgentOutput,
    ManualAgentState,
    ManualRequest,
    VisionAgentState,
    VisionRequest,
)

__all__ += [
    "DataRequest",
    "DataAgentInput",
    "DataAgentOutput",
    "DataAgentState",
    "ManualRequest",
    "ManualAgentInput",
    "ManualAgentOutput",
    "ManualAgentState",
    "VisionRequest",
    "VisionAgentState",
]
