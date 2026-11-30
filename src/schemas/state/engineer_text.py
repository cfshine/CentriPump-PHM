"""工程师文本输入状态。"""

from __future__ import annotations

from pydantic import Field

from .common import EngineerTextStatus, StateModel


class EngineerTextState(StateModel):
    """工程师现场描述的处理结果。"""

    status: EngineerTextStatus = "PENDING"
    text: str = ""
    summary: str = ""
    observations: list[str] = Field(default_factory=list)
    requests: list[str] = Field(default_factory=list)
    error: str = ""


__all__ = ["EngineerTextState"]
