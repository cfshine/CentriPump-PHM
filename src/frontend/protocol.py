"""设备数据与工单协议层：由接口方声明可用设备通道、危险区间、专属计算指标及工单视图契约。

控制台只负责按本协议动态渲染曲线、计算指标与工单列，不硬编码任何固定测点或指标结构。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.frontend.incidents import effective_thresholds


def build_default_channel_schemas(threshold_overrides: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """根据当前设备有效阈值构建协议化的 8 路离心泵测点及专属指标清单。"""
    th = effective_thresholds(threshold_overrides)
    tw, tt = th["temp_warn"], th["temp_trip"]
    vw, vt = th["vib_warn"], th["vib_trip"]
    pw, pt = th["press_in_warn"], th["press_in_trip"]
    fw = th["flow_warn"]
    ch, cl = th["current_high"], th["current_low"]

    return [
        {
            "key": "temp_de",
            "label": "驱动端轴承温度",
            "unit": "℃",
            "group": "机械温振",
            "color": "#c4312b",
            "decimals": 1,
            "min_span": 8.0,
            "danger_zones": {"direction": "high", "warn": tw, "trip": tt, "range_text": f"预警 ≥ {tw}℃ · 停机 ≥ {tt}℃"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前温度", "op": "latest"},
                {"id": "danger_dist", "label": "停机裕度", "op": "danger_margin"},
                {"id": "rise_rate", "label": "温升速率", "op": "rate_eta"},
                {"id": "de_nde_diff", "label": "DE-NDE 温差", "op": "diff", "other": "temp_nde", "unit": "℃"},
                {"id": "vib_temp_idx", "label": "温振耦合度", "op": "coupled", "other": "vib_de", "a_base": 45.0, "a_span": 35.0, "b_base": 1.4, "b_span": 3.1},
                {"id": "breach_stat", "label": "区间峰值", "op": "breach_peak"},
            ],
        },
        {
            "key": "temp_nde",
            "label": "非驱动端轴承温度",
            "unit": "℃",
            "group": "机械温振",
            "color": "#d97706",
            "decimals": 1,
            "min_span": 8.0,
            "danger_zones": {"direction": "high", "warn": tw, "trip": tt, "range_text": f"预警 ≥ {tw}℃ · 停机 ≥ {tt}℃"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前温度", "op": "latest"},
                {"id": "danger_dist", "label": "停机裕度", "op": "danger_margin"},
                {"id": "rise_rate", "label": "温升速率", "op": "rate_eta"},
                {"id": "nde_de_diff", "label": "NDE-DE 温差", "op": "diff", "other": "temp_de", "unit": "℃"},
                {"id": "breach_stat", "label": "区间峰值", "op": "breach_peak"},
                {"id": "extrema", "label": "峰谷范围", "op": "extrema_band"},
            ],
        },
        {
            "key": "vib_de",
            "label": "驱动端振动 RMS",
            "unit": "mm/s",
            "group": "机械温振",
            "color": "#255482",
            "decimals": 2,
            "min_span": 1.5,
            "danger_zones": {"direction": "high", "warn": vw, "trip": vt, "range_text": f"B/C 预警 ≥ {vw} · 停机 ≥ {vt} mm/s"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前振动", "op": "latest"},
                {"id": "danger_dist", "label": "振动裕度", "op": "danger_margin"},
                {"id": "vib_growth", "label": "增长速率", "op": "rate_eta"},
                {"id": "crest", "label": "波峰冲击比", "op": "crest_factor"},
                {"id": "vib_temp_idx", "label": "振温耦合度", "op": "coupled", "other": "temp_de", "a_base": 1.4, "a_span": 3.1, "b_base": 45.0, "b_span": 35.0},
                {"id": "breach_stat", "label": "区间峰值", "op": "breach_peak"},
            ],
        },
        {
            "key": "vib_nde",
            "label": "非驱动端振动 RMS",
            "unit": "mm/s",
            "group": "机械温振",
            "color": "#4f7ba7",
            "decimals": 2,
            "min_span": 1.5,
            "danger_zones": {"direction": "high", "warn": vw, "trip": vt, "range_text": f"预警 ≥ {vw} · 停机 ≥ {vt} mm/s"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前振动", "op": "latest"},
                {"id": "danger_dist", "label": "振动裕度", "op": "danger_margin"},
                {"id": "vib_growth", "label": "增长速率", "op": "rate_eta"},
                {"id": "crest", "label": "波峰冲击比", "op": "crest_factor"},
                {"id": "de_nde_ratio", "label": "DE/NDE 振幅比", "op": "ratio", "num": "vib_de", "den": "vib_nde", "unit": "×"},
                {"id": "breach_stat", "label": "区间峰值", "op": "breach_peak"},
            ],
        },
        {
            "key": "press_in",
            "label": "泵入口吸入压力",
            "unit": "MPa",
            "group": "水力电气",
            "color": "#1b7345",
            "decimals": 3,
            "min_span": 0.08,
            "danger_zones": {"direction": "low", "warn": pw, "trip": pt, "range_text": f"汽蚀预警 ≤ {pw} · 危险 ≤ {pt} MPa"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前压力", "op": "latest"},
                {"id": "danger_dist", "label": "汽蚀裕度", "op": "danger_margin"},
                {"id": "drop_rate", "label": "压降速率", "op": "rate_eta"},
                {"id": "cav_index", "label": "汽蚀风险指数", "op": "cavitation_risk", "vib_key": "vib_de", "flow_key": "flow"},
                {"id": "breach_stat", "label": "区间最低", "op": "breach_peak"},
                {"id": "extrema", "label": "峰谷范围", "op": "extrema_band"},
            ],
        },
        {
            "key": "press_out",
            "label": "泵出口排出压力",
            "unit": "MPa",
            "group": "水力电气",
            "color": "#0f766e",
            "decimals": 3,
            "min_span": 0.08,
            "danger_zones": {"direction": "band", "warn": None, "trip": None, "range_text": "稳态扬程参考 0.25–0.36 MPa"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前压力", "op": "latest"},
                {"id": "pump_dp", "label": "扬程压差 ΔP", "op": "diff", "other": "press_in", "unit": "MPa"},
                {"id": "dp_rate", "label": "变化速率", "op": "rate_eta"},
                {"id": "pulsation", "label": "脉动 CV", "op": "volatility"},
                {"id": "extrema", "label": "峰谷范围", "op": "extrema_band"},
                {"id": "hyd_kw", "label": "有效水力功率", "op": "hydraulic_power", "flow_key": "flow", "pin_key": "press_in"},
            ],
        },
        {
            "key": "flow",
            "label": "输送流量",
            "unit": "m³/h",
            "group": "水力电气",
            "color": "#1d4ed8",
            "decimals": 2,
            "min_span": 16.0,
            "danger_zones": {"direction": "low", "warn": fw, "trip": None, "range_text": f"低流量喘振预警 < {fw} m³/h"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前流量", "op": "latest"},
                {"id": "danger_dist", "label": "低流量裕度", "op": "danger_margin"},
                {"id": "flow_rate_chg", "label": "变化速率", "op": "rate_eta"},
                {"id": "flow_cv", "label": "脉动 CV", "op": "volatility"},
                {"id": "dp_per_flow", "label": "管阻比 ΔP/Q", "op": "dp_flow_ratio", "pout_key": "press_out", "pin_key": "press_in"},
                {"id": "hyd_kw", "label": "有效水力功率", "op": "hydraulic_power", "pout_key": "press_out", "pin_key": "press_in"},
            ],
        },
        {
            "key": "current",
            "label": "电机三相电流",
            "unit": "A",
            "group": "水力电气",
            "color": "#6d28d9",
            "decimals": 2,
            "min_span": 4.0,
            "danger_zones": {"direction": "high", "warn": ch, "trip": ch + 4.0, "range_text": f"空载底线 < {cl}A · 过载 ≥ {ch}A"},
            "metrics_spec": [
                {"id": "axis_val", "label": "当前电流", "op": "latest"},
                {"id": "danger_dist", "label": "过载裕度", "op": "danger_margin"},
                {"id": "cur_rate", "label": "变化速率", "op": "rate_eta"},
                {"id": "cur_per_flow", "label": "单位流量电流", "op": "ratio", "num": "current", "den": "flow", "unit": "A/(m³/h)"},
                {"id": "eff_proxy", "label": "机电水力能效", "op": "efficiency_proxy", "flow_key": "flow", "pout_key": "press_out", "pin_key": "press_in"},
                {"id": "breach_stat", "label": "区间峰值", "op": "breach_peak"},
            ],
        },
    ]


def build_ticket_schema() -> dict[str, Any]:
    """工单界面协议描述：声明表头列结构、状态含义与支持动作，控制台按协议动态装配表格。"""
    return {
        "protocol": "centripump.ticket.v1",
        "empty_title": "无工单",
        "empty_hint": "",
        "columns": [
            {"key": "device", "label": "设备信息", "kind": "device_link"},
            {"key": "location", "label": "位置信息", "kind": "text"},
            {"key": "severity", "label": "严重程度", "kind": "severity_badge"},
            {"key": "category", "label": "错误分类 / 现象", "kind": "category_detail"},
            {"key": "reporter", "label": "上报者", "kind": "reporter"},
            {"key": "status", "label": "状态", "kind": "status_badge"},
            {"key": "actions", "label": "处置操作", "kind": "ticket_actions"},
        ],
    }


__all__ = ["build_default_channel_schemas", "build_ticket_schema"]
