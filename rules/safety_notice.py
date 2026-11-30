"""时序紧急指标校验引擎（紧跟 data 模块运行，零大模型调用，单纯报告最紧急的越限遥测指标）。

核心设计定位：
1. 仅读取客观时序数据 ``DataState``（不读取视觉、文本关键词、手册动作或归因冲突）；无有效时序数据时直接返回空状态 ``NONE``。
2. 当时序测点越过停机红线或发生机电过载伴断流/失压时，将 ``severity`` 置为 ``DANGER`` 且 ``popup_required=True``，在 ``hard_triggers`` 中仅列出最紧急的实测极值指标，不附带冗长操作说教。
3. 未触发停机红线但存在常规阈值偏离时，置为 ``NOTICE``（``popup_required=False``），仅记录越限预警指标。
"""

from __future__ import annotations

import hashlib
import json

from rules.thresholds import (
    ACTIVE_STATES,
    FLOW_WARN_LOW_M3H,
    PRESS_IN_TRIP_MPA,
    PRESS_IN_WARN_MPA,
    RULE_CATALOG,
    TEMP_SLOPE_SHARP,
    TEMP_TRIP_C,
    TEMP_WARN_C,
    VIB_TRIP_MM_S,
    VIB_WARN_MM_S,
)
from src.schemas.state import (
    DEFAULT_REFERENCE_DISCLAIMER,
    AlertSeverity,
    AlertState,
    DataState,
    DiagnosisState,
    find_measurement,
)

TRIP_FLAGS: frozenset[str] = frozenset(
    {
        "BEARING_TEMP_DE_TRIP",
        "BEARING_TEMP_NDE_TRIP",
        "BEARING_TEMP_DE_RAMP_SHARP",
        "VIB_DE_TRIP",
        "VIB_NDE_TRIP",
        "PRESS_IN_TRIP",
    }
)

WARN_FLAGS: frozenset[str] = frozenset(
    {
        "BEARING_TEMP_DE_WARN",
        "BEARING_TEMP_NDE_WARN",
        "BEARING_TEMP_DE_RAMP_SLOW",
        "VIB_DE_WARN",
        "VIB_NDE_WARN",
        "VIB_BOTH_HIGH",
        "VIB_DE_DOMINANT",
        "VIB_NDE_DOMINANT",
        "CURRENT_HIGH",
        "CURRENT_LOW",
        "PRESS_IN_LOW",
        "PRESS_OUT_DEV",
        "FLOW_DEV",
        "CV_UNSTABLE",
    }
)


def _dedupe(items: list[str]) -> list[str]:
    return [x for x in dict.fromkeys(s.strip() for s in items if s and s.strip())]


def _compute_alert_id(
    severity: AlertSeverity,
    triggers: list[str],
    has_conflict: bool = False,
) -> str:
    payload = {
        "severity": severity.value,
        "triggers": triggers,
        "has_conflict": has_conflict,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _active_segment_low_flow(data: DataState) -> tuple[bool, float | None]:
    """检查全窗口及任一活跃工况分段的平均流量是否低于低流量预警线。"""
    active_seg_keys = {
        f"phase:{seg.index}"
        for seg in (data.segments or [])
        if seg.state in ACTIVE_STATES
    }
    lowest: float | None = None
    for m in data.measurements or []:
        if m.name != "avg_flow":
            continue
        if m.segment == "overall" or m.segment in active_seg_keys:
            if m.value < FLOW_WARN_LOW_M3H:
                lowest = m.value if lowest is None else min(lowest, m.value)
    return (lowest is not None), lowest


def _peak_segment_metric(data: DataState, metric_name: str) -> float | None:
    vals = [m.value for m in (data.measurements or []) if m.name == metric_name]
    return max(vals) if vals else None


def _format_warn_metric(flag: str, data: DataState) -> str:
    max_t_de = find_measurement(data.measurements, "max_temp_de")
    max_t_nde = find_measurement(data.measurements, "max_temp_nde")
    max_v_de = find_measurement(data.measurements, "max_vib_de")
    max_v_nde = find_measurement(data.measurements, "max_vib_nde")
    min_p_in = find_measurement(data.measurements, "min_press_in")
    avg_flow = find_measurement(data.measurements, "avg_flow")
    peak_curr = _peak_segment_metric(data, "max_motor_current")
    peak_slope = _peak_segment_metric(data, "slope_temp_de")

    if flag == "BEARING_TEMP_DE_WARN" and max_t_de is not None:
        return f"驱动端最高轴承温度 {max_t_de:.1f}℃（超预警线 {TEMP_WARN_C:.0f}℃）"
    if flag == "BEARING_TEMP_NDE_WARN" and max_t_nde is not None:
        return f"非驱动端最高轴承温度 {max_t_nde:.1f}℃（超预警线 {TEMP_WARN_C:.0f}℃）"
    if flag == "BEARING_TEMP_DE_RAMP_SLOW" and peak_slope is not None:
        return f"驱动端轴承温升速率 {peak_slope:.2f}℃/min（持续缓慢温升）"
    if flag == "VIB_DE_WARN" and max_v_de is not None:
        return f"驱动端最高振动 {max_v_de:.2f} mm/s（超预警线 {VIB_WARN_MM_S} mm/s）"
    if flag == "VIB_NDE_WARN" and max_v_nde is not None:
        return f"非驱动端最高振动 {max_v_nde:.2f} mm/s（超预警线 {VIB_WARN_MM_S} mm/s）"
    if flag == "PRESS_IN_LOW" and min_p_in is not None:
        return f"入口最低压力 {min_p_in:.3f} MPa（低于预警线 {PRESS_IN_WARN_MPA:.2f} MPa）"
    if flag == "CURRENT_HIGH" and peak_curr is not None:
        return f"电机峰值电流 {peak_curr:.1f} A（超出额定满载区间）"
    if flag == "FLOW_DEV" and avg_flow is not None:
        return f"窗口平均流量 {avg_flow:.1f} m³/h（偏离额定正常区间）"

    meta = RULE_CATALOG.get(flag, {})
    return f"{meta.get('label', flag)}（{flag}）"


def build_safety_notice(state_or_data: DiagnosisState | DataState) -> AlertState:
    """仅基于时序数据 ``DataState`` 提取并报告最紧急的越限遥测指标。"""
    data = state_or_data.data if isinstance(state_or_data, DiagnosisState) else state_or_data
    if data.quality.status not in ("OK", "PARTIAL"):
        return AlertState()

    flags = set(data.threshold_flags or [])
    urgent_metrics: list[str] = []
    covered_trip_flags: set[str] = set()

    max_temp_de = find_measurement(data.measurements, "max_temp_de")
    if (max_temp_de is not None and max_temp_de >= TEMP_TRIP_C) or "BEARING_TEMP_DE_TRIP" in flags:
        covered_trip_flags.add("BEARING_TEMP_DE_TRIP")
        urgent_metrics.append(
            f"驱动端最高轴承温度 {max_temp_de:.1f}℃（越过停机红线 {TEMP_TRIP_C:.0f}℃）"
            if max_temp_de is not None
            else f"驱动端轴承温度越过停机红线（≥ {TEMP_TRIP_C:.0f}℃）"
        )

    max_temp_nde = find_measurement(data.measurements, "max_temp_nde")
    if (max_temp_nde is not None and max_temp_nde >= TEMP_TRIP_C) or "BEARING_TEMP_NDE_TRIP" in flags:
        covered_trip_flags.add("BEARING_TEMP_NDE_TRIP")
        urgent_metrics.append(
            f"非驱动端最高轴承温度 {max_temp_nde:.1f}℃（越过停机红线 {TEMP_TRIP_C:.0f}℃）"
            if max_temp_nde is not None
            else f"非驱动端轴承温度越过停机红线（≥ {TEMP_TRIP_C:.0f}℃）"
        )

    peak_slope_temp = _peak_segment_metric(data, "slope_temp_de")
    if "BEARING_TEMP_DE_RAMP_SHARP" in flags:
        covered_trip_flags.add("BEARING_TEMP_DE_RAMP_SHARP")
        urgent_metrics.append(
            f"驱动端轴承峰值温升速率 {peak_slope_temp:.2f}℃/min（越过急剧温升线 {TEMP_SLOPE_SHARP:.2f}℃/min）"
            if peak_slope_temp is not None
            else f"驱动端轴承急剧温升（≥ {TEMP_SLOPE_SHARP:.2f}℃/min）"
        )

    max_vib_de = find_measurement(data.measurements, "max_vib_de")
    if (max_vib_de is not None and max_vib_de >= VIB_TRIP_MM_S) or "VIB_DE_TRIP" in flags:
        covered_trip_flags.add("VIB_DE_TRIP")
        urgent_metrics.append(
            f"驱动端最高振动 {max_vib_de:.2f} mm/s（越过停机红线 {VIB_TRIP_MM_S} mm/s）"
            if max_vib_de is not None
            else f"驱动端振动越过停机红线（≥ {VIB_TRIP_MM_S} mm/s）"
        )

    max_vib_nde = find_measurement(data.measurements, "max_vib_nde")
    if (max_vib_nde is not None and max_vib_nde >= VIB_TRIP_MM_S) or "VIB_NDE_TRIP" in flags:
        covered_trip_flags.add("VIB_NDE_TRIP")
        urgent_metrics.append(
            f"非驱动端最高振动 {max_vib_nde:.2f} mm/s（越过停机红线 {VIB_TRIP_MM_S} mm/s）"
            if max_vib_nde is not None
            else f"非驱动端振动越过停机红线（≥ {VIB_TRIP_MM_S} mm/s）"
        )

    min_press_in = find_measurement(data.measurements, "min_press_in")
    if (min_press_in is not None and min_press_in <= PRESS_IN_TRIP_MPA) or "PRESS_IN_TRIP" in flags:
        covered_trip_flags.add("PRESS_IN_TRIP")
        urgent_metrics.append(
            f"入口最低吸上压力 {min_press_in:.3f} MPa（跌破停机红线 {PRESS_IN_TRIP_MPA} MPa）"
            if min_press_in is not None
            else f"入口吸上压力跌破停机红线（≤ {PRESS_IN_TRIP_MPA} MPa）"
        )

    low_flow_hit, low_flow_val = _active_segment_low_flow(data)
    suction_low = (
        bool(flags.intersection({"PRESS_IN_LOW", "PRESS_IN_TRIP"}))
        or (min_press_in is not None and min_press_in < PRESS_IN_WARN_MPA)
    )
    if "CURRENT_HIGH" in flags and (low_flow_hit or suction_low):
        peak_curr = _peak_segment_metric(data, "max_motor_current") or _peak_segment_metric(data, "avg_motor_current")
        parts: list[str] = []
        if peak_curr is not None:
            parts.append(f"峰值电流 {peak_curr:.1f} A")
        if low_flow_val is not None:
            parts.append(f"最低活跃段流量 {low_flow_val:.1f} m³/h")
        elif min_press_in is not None:
            parts.append(f"入口最低压力 {min_press_in:.3f} MPa")
        detail = f"（{'，'.join(parts)}）" if parts else ""
        urgent_metrics.append(f"电机过载伴低流量/低压紧急指标{detail}")

    for flag in sorted(flags.intersection(TRIP_FLAGS) - covered_trip_flags):
        meta = RULE_CATALOG.get(flag, {})
        urgent_metrics.append(f"{meta.get('label', flag)}（{flag}）")

    urgent_metrics = _dedupe(urgent_metrics)
    if urgent_metrics:
        return AlertState(
            severity=AlertSeverity.DANGER,
            popup_required=True,
            has_ai_conflict=False,
            alert_id=_compute_alert_id(AlertSeverity.DANGER, urgent_metrics),
            title="紧急指标告警",
            hard_triggers=urgent_metrics,
            safety_measures=[],
            handling_and_diagnosis_guide=[],
            disclaimer=DEFAULT_REFERENCE_DISCLAIMER,
        )

    warn_metrics: list[str] = []
    for flag in sorted(flags.intersection(WARN_FLAGS)):
        warn_metrics.append(_format_warn_metric(flag, data))
    if (
        max_temp_nde is not None
        and TEMP_WARN_C <= max_temp_nde < TEMP_TRIP_C
        and "BEARING_TEMP_NDE_WARN" not in flags
    ):
        warn_metrics.append(f"非驱动端最高轴承温度 {max_temp_nde:.1f}℃（超预警线 {TEMP_WARN_C:.0f}℃）")

    warn_metrics = _dedupe(warn_metrics)[:3]
    if warn_metrics:
        return AlertState(
            severity=AlertSeverity.NOTICE,
            popup_required=False,
            has_ai_conflict=False,
            alert_id=_compute_alert_id(AlertSeverity.NOTICE, warn_metrics),
            title="异常指标提示",
            hard_triggers=warn_metrics,
            safety_measures=[],
            handling_and_diagnosis_guide=[],
            disclaimer=DEFAULT_REFERENCE_DISCLAIMER,
        )

    return AlertState()


def merge_review_conflict_into_alert(
    alert: AlertState,
    conflicts: list[str],
) -> AlertState:
    """兼容保留接口（格式护栏不再升级安全状态）。"""
    _ = conflicts
    return alert


__all__ = ["TRIP_FLAGS", "WARN_FLAGS", "build_safety_notice", "merge_review_conflict_into_alert"]
