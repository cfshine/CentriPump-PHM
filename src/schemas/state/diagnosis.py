"""LangGraph 全局状态与其唯一构造入口（Schema 5.0）。"""

from __future__ import annotations

from pydantic import Field

from .alert import AlertState
from .archive import ArchiveState
from .common import StateModel
from .context import ContextState, ImageRef
from .data import DataState
from .engineer_text import EngineerTextState
from .manual import ManualState
from .reasoning import ReasoningState
from .session import SessionState
from .vision import VisionState
from .workflow import WorkflowState


class DiagnosisState(StateModel):
    """CentriPump-PHM 的全局状态契约（Schema 5.0）。"""

    context: ContextState

    engineer_text: EngineerTextState = Field(default_factory=EngineerTextState)
    data: DataState = Field(default_factory=DataState)
    vision: VisionState = Field(default_factory=VisionState)
    manual: ManualState = Field(default_factory=ManualState)
    reasoning: ReasoningState = Field(default_factory=ReasoningState)
    alert: AlertState = Field(default_factory=AlertState)
    session: SessionState = Field(default_factory=SessionState)
    archive: ArchiveState = Field(default_factory=ArchiveState)
    workflow: WorkflowState = Field(default_factory=WorkflowState)


def create_initial_state(
    *,
    trace_id: str,
    device_id: str,
    start_time: str = "",
    end_time: str = "",
    user_query: str = "",
    alarm_code: str | None = None,
    image_refs: list[ImageRef] | None = None,
    telemetry_uri: str = "",
) -> DiagnosisState:
    """创建一次智能诊断与连续排障会话的初始状态。"""

    return DiagnosisState(
        context=ContextState(
            trace_id=trace_id,
            device_id=device_id,
            start_time=start_time,
            end_time=end_time,
            user_query=user_query,
            alarm_code=alarm_code,
            image_refs=list(image_refs or []),
            telemetry_uri=telemetry_uri,
        )
    )


__all__ = ["DiagnosisState", "create_initial_state"]
