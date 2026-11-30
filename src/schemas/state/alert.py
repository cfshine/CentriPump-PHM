"""确定性硬性安全提醒状态（替代原门禁，从不拦截或删改智能助理回复）。"""

from __future__ import annotations

from pydantic import Field

from .common import AlertSeverity, StateModel

DEFAULT_REFERENCE_DISCLAIMER = (
    "智能助理意见仅供参考，不可作为权威信源；"
    "若智能助理建议与硬性安全要求冲突，一律以硬性安全要求与现场实测为准。"
)


class AlertState(StateModel):
    """硬性安全条件核查产生的通知与弹窗提醒状态。"""

    severity: AlertSeverity = AlertSeverity.NONE
    popup_required: bool = False
    has_ai_conflict: bool = False
    alert_id: str = ""
    title: str = ""
    hard_triggers: list[str] = Field(default_factory=list)
    safety_measures: list[str] = Field(default_factory=list)
    handling_and_diagnosis_guide: list[str] = Field(default_factory=list)
    disclaimer: str = DEFAULT_REFERENCE_DISCLAIMER


__all__ = ["AlertState", "DEFAULT_REFERENCE_DISCLAIMER"]
