"""子图私有契约：不接收主图全量状态，不保存不可序列化运行对象。"""
from typing import Literal
from pydantic import ConfigDict, Field, model_validator
from datetime import datetime, timezone
from .common import StateModel
from .data import DataState
from .manual import ManualState
from .context import ImageRef
from .vision import VisionState


class DataRequest(StateModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    trace_id: str = Field(min_length=1)
    invocation_id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)
    start_time: str
    end_time: str
    telemetry_uri: str = ""
    analysis_mode: Literal["online", "offline"] = "online"

    @model_validator(mode="after")
    def validate_window(self):
        def utc(value):
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
        start, end = utc(self.start_time), utc(self.end_time)
        if start >= end:
            raise ValueError("子图数据窗口起点必须早于终点")
        if not self.trace_id.strip() or not self.device_id.strip():
            raise ValueError("子图任务及设备身份不能为空白")
        object.__setattr__(self, "start_time", start.isoformat())
        object.__setattr__(self, "end_time", end.isoformat())
        return self


class DataAgentInput(StateModel):
    request: DataRequest


class DataAgentOutput(StateModel):
    data: DataState = Field(default_factory=DataState)


class DataAgentState(DataAgentInput, DataAgentOutput):
    raw_artifact_id: str = ""
    records_count: int = 0


class VisionRequest(StateModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    trace_id: str = Field(min_length=1)
    invocation_id: str = Field(min_length=1)
    device_id: str
    alarm_code: str | None = None
    image_refs: list[ImageRef] = Field(default_factory=list)


class VisionAgentState(StateModel):
    request: VisionRequest
    vision: VisionState = Field(default_factory=VisionState)


class ManualRequest(StateModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    trace_id: str = Field(min_length=1)
    invocation_id: str = Field(min_length=1)
    query: str
    evidence_summary: str = ""
    history: str = ""
    max_sub_questions: int = Field(default=4, ge=1, le=8)
    top_k: int = Field(default=3, ge=1, le=20)
    use_review: bool = True
    use_rewrite: bool = True
    include_synthesis: bool = False
    analysis_mode: Literal["online", "offline"] = "online"


class ManualAgentInput(StateModel):
    request: ManualRequest


class ManualAgentOutput(StateModel):
    rewrite: dict = Field(default_factory=dict)
    retrieval_ref: str = ""
    review: dict | None = None
    retrieval_rounds: int = 0
    error: str = ""
    context: str = ""
    manual: ManualState | None = None


class ManualAgentState(ManualAgentInput, ManualAgentOutput):
    review_hits: list[str] = Field(default_factory=list)
    supplement_error: str = ""


__all__ = ["DataRequest", "DataAgentInput", "DataAgentOutput", "DataAgentState",
           "ManualRequest", "ManualAgentInput", "ManualAgentOutput", "ManualAgentState",
           "VisionRequest", "VisionAgentState"]
