"""Step 7 最终交付状态。"""

from __future__ import annotations

from pydantic import Field

from .common import EvidenceRef, StateModel


class DeliveryState(StateModel):
    """工单交付元数据。

    保存摘要、受保护动作、工单身份和证据链；Markdown 正文由入口导出。
    """

    diagnosed_at: str = ""
    report_sha256: str = ""
    report_uri: str = ""
    traceability: list[EvidenceRef] = Field(default_factory=list)
    dispatch_type: str = ""
    summary: str = ""
    action_items: list[str] = Field(default_factory=list)


__all__ = ["DeliveryState"]
