"""生产级 SCADA 实时遥测存储：物理校验、国标阈值标注、原子幂等入库与留存裁剪。

本模块仅服务于生产运行态，不包含任何样本源库、回放模拟器或全表清空逻辑。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
import math
import re
from threading import RLock
from typing import Any

from sqlalchemy import delete, func, select

from rules import thresholds
from src.sub_agents.data_agent.repository import OperatingState, ScadaTelemetry
from src.utils import database as db_mod

_HMS_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_INGEST_LOCK = RLock()

_PHYSICAL_BOUNDS: dict[str, tuple[float, float, str]] = {
    "flow_rate": (0.0, 5000.0, "瞬时输送流量 (m³/h)"),
    "press_out": (-0.2, 20.0, "泵出口压力 (MPa)"),
    "press_in": (-0.2, 5.0, "泵入口压力 (MPa)"),
    "temp_de": (-50.0, 300.0, "驱动端轴承温度 (℃)"),
    "temp_nde": (-50.0, 300.0, "非驱动端轴承温度 (℃)"),
    "vib_rms_de": (0.0, 200.0, "驱动端振动速度 RMS (mm/s)"),
    "vib_rms_nde": (0.0, 200.0, "非驱动端振动速度 RMS (mm/s)"),
    "motor_current": (0.0, 5000.0, "电机三相电流 (A)"),
}


def parse_flexible_timestamp(raw_ts: str, default_date: date | None = None) -> datetime:
    """将 ``HH:MM[:SS]`` 或 ISO 8601 字符串归一化为 UTC naive ``datetime``。"""
    text = (raw_ts or "").strip()
    if not text:
        raise ValueError("时间戳不能为空")

    base_date = default_date or datetime.now(timezone.utc).date()
    m = _HMS_RE.match(text)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2))
        ss = int(m.group(3) or "0")
        try:
            return datetime.combine(base_date, datetime.min.time().replace(hour=hh, minute=mm, second=ss))
        except ValueError as exc:
            raise ValueError(f"时间格式无效：{raw_ts}") from exc

    normalized = text.replace(" ", "T")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"时间格式无效：{raw_ts}") from exc
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def validate_frame_values(frame: dict[str, Any]) -> dict[str, float]:
    """校验单帧 SCADA 测点全部为有限浮点数且处于合理物理边界内。"""
    parsed: dict[str, float] = {}
    for field, (low, high, label) in _PHYSICAL_BOUNDS.items():
        if field not in frame or frame[field] is None:
            raise ValueError(f"缺少测点字段：{field}")
        try:
            val = float(frame[field])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} 必须为数值：{frame[field]}") from exc
        if not math.isfinite(val):
            raise ValueError(f"{label} 存在 NaN 或无穷大")
        if val < low or val > high:
            raise ValueError(f"{label} 超出合理物理边界 [{low}, {high}]：{val}")
        parsed[field] = val
    return parsed


_EXTERNAL_STATE_ALIASES: dict[str, OperatingState] = {
    "OK": OperatingState.NORMAL,
    "RUNNING": OperatingState.NORMAL,
    "RUN": OperatingState.NORMAL,
    "ACTIVE": OperatingState.NORMAL,
    "STEADY": OperatingState.NORMAL,
    "WARN": OperatingState.WARNING,
    "ALARM": OperatingState.WARNING,
    "ALERT": OperatingState.WARNING,
    "CRITICAL": OperatingState.WARNING,
    "FAULT": OperatingState.WARNING,
    "HIGH": OperatingState.WARNING,
    "CAVITATION": OperatingState.CRITICAL_CAVITATION,
    "UNBALANCE": OperatingState.UNBALANCE_MISALIGNMENT,
    "MISALIGNMENT": OperatingState.UNBALANCE_MISALIGNMENT,
    "STANDBY": OperatingState.TRIP_SHUTDOWN,
    "STOP": OperatingState.TRIP_SHUTDOWN,
    "STOPPED": OperatingState.TRIP_SHUTDOWN,
    "OFF": OperatingState.TRIP_SHUTDOWN,
    "IDLE": OperatingState.TRIP_SHUTDOWN,
    "SHUTDOWN": OperatingState.TRIP_SHUTDOWN,
    "LOTO": OperatingState.TRIP_SHUTDOWN,
}


def compute_frame_alarm_and_state(frame: dict[str, Any]) -> tuple[OperatingState, str]:
    """根据测点值与国标阈值自动补全状态机标签与 ISA-5.1 报警码，兼容常见外部 PLC 状态名。"""
    raw_state = str(frame.get("operating_state") or "").strip().upper()
    raw_alarm = str(frame.get("alarm_code") or "").strip()

    temp_de = float(frame["temp_de"])
    temp_nde = float(frame["temp_nde"])
    vib_de = float(frame["vib_rms_de"])
    vib_nde = float(frame["vib_rms_nde"])
    press_in = float(frame["press_in"])
    flow_rate = float(frame["flow_rate"])
    current = float(frame["motor_current"])

    codes: list[str] = []
    if temp_de >= thresholds.TEMP_TRIP_C or temp_nde >= thresholds.TEMP_TRIP_C:
        codes.append("TAHH-101")
    elif temp_de >= thresholds.TEMP_WARN_C or temp_nde >= thresholds.TEMP_WARN_C:
        codes.append("TAH-101")

    if vib_de > thresholds.VIB_TRIP_MM_S or vib_nde > thresholds.VIB_TRIP_MM_S:
        codes.append("VAHH-102")
    elif vib_de > thresholds.VIB_WARN_MM_S or vib_nde > thresholds.VIB_WARN_MM_S:
        codes.append("VAH-102")

    if press_in <= thresholds.PRESS_IN_TRIP_MPA:
        codes.append("PALL-103")
    elif press_in <= thresholds.PRESS_IN_WARN_MPA:
        codes.append("PAL-103")

    if flow_rate < thresholds.FLOW_WARN_LOW_M3H and current > thresholds.CURRENT_LOW_A:
        codes.append("FAL-104")
    if current > thresholds.CURRENT_HIGH_A:
        codes.append("IAHH-105")

    if raw_state:
        if raw_state in _EXTERNAL_STATE_ALIASES:
            mapped = _EXTERNAL_STATE_ALIASES[raw_state]
            if mapped == OperatingState.WARNING and "PALL-103" in codes:
                op_state = OperatingState.CRITICAL_CAVITATION
            else:
                op_state = mapped
        else:
            try:
                op_state = OperatingState(raw_state)
            except ValueError as exc:
                raise ValueError(f"不支持的运行状态：{raw_state}") from exc
    elif (
        temp_de >= thresholds.TEMP_TRIP_C
        or temp_nde >= thresholds.TEMP_TRIP_C
        or vib_de >= thresholds.VIB_TRIP_MM_S
        or vib_nde >= thresholds.VIB_TRIP_MM_S
        or press_in <= thresholds.PRESS_IN_TRIP_MPA
    ):
        op_state = OperatingState.WARNING
    elif codes:
        op_state = OperatingState.DEGRADING
    else:
        op_state = OperatingState.NORMAL

    alarm_code = raw_alarm if raw_alarm else (";".join(codes) if codes else "NONE")
    if op_state in (OperatingState.NORMAL, OperatingState.TRIP_SHUTDOWN) and not raw_alarm:
        alarm_code = "NONE"
    return op_state, alarm_code


def ingest_scada_frames(frames: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """原子幂等写入 SCADA 采样帧至实时表 ``scada_telemetry``。"""
    if not frames:
        return {
            "ingested": 0,
            "inserted": 0,
            "updated": 0,
            "devices": [],
            "device_latest": {},
            "latest_timestamp": "",
        }

    prepared: list[tuple[str, datetime, dict[str, Any]]] = []
    by_device_ts: dict[str, set[datetime]] = {}
    for raw in frames:
        device_id = str(raw.get("device_id") or "").strip()
        if not device_id:
            raise ValueError("device_id 不能为空")
        ts_dt = (
            raw["timestamp"]
            if isinstance(raw["timestamp"], datetime)
            else parse_flexible_timestamp(str(raw.get("timestamp") or ""))
        )
        if ts_dt.tzinfo is not None:
            ts_dt = ts_dt.astimezone(timezone.utc).replace(tzinfo=None)
        validated = validate_frame_values(raw)
        op_state, alarm_code = compute_frame_alarm_and_state({**raw, **validated})
        values = {
            **validated,
            "operating_state": op_state,
            "alarm_code": alarm_code,
        }
        prepared.append((device_id, ts_dt, values))
        by_device_ts.setdefault(device_id, set()).add(ts_dt)

    inserted = 0
    updated = 0
    latest_dt: datetime | None = None
    device_latest: dict[str, dict[str, Any]] = {}

    with _INGEST_LOCK:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            existing_map: dict[tuple[str, datetime], ScadaTelemetry] = {}
            for dev_id, ts_set in by_device_ts.items():
                ts_list = list(ts_set)
                for chunk_idx in range(0, len(ts_list), 400):
                    ts_chunk = ts_list[chunk_idx : chunk_idx + 400]
                    rows = db.scalars(
                        select(ScadaTelemetry).where(
                            ScadaTelemetry.device_id == dev_id,
                            ScadaTelemetry.timestamp.in_(ts_chunk),
                        )
                    ).all()
                    for row in rows:
                        existing_map[(row.device_id, row.timestamp)] = row

            for device_id, ts_dt, values in prepared:
                key = (device_id, ts_dt)
                existing = existing_map.get(key)
                if existing is not None:
                    for k, v in values.items():
                        setattr(existing, k, v)
                    updated += 1
                else:
                    row = ScadaTelemetry(
                        device_id=device_id,
                        timestamp=ts_dt,
                        **values,
                    )
                    db.add(row)
                    existing_map[key] = row
                    inserted += 1

                if latest_dt is None or ts_dt > latest_dt:
                    latest_dt = ts_dt
                cur_dev = device_latest.get(device_id)
                if cur_dev is None:
                    device_latest[device_id] = {"latest_ts": ts_dt, "count": 1}
                else:
                    cur_dev["count"] += 1
                    if ts_dt > cur_dev["latest_ts"]:
                        cur_dev["latest_ts"] = ts_dt

    serialized_dev_latest = {
        dev: {"latest_ts": info["latest_ts"].isoformat(), "count": info["count"]}
        for dev, info in sorted(device_latest.items())
    }
    return {
        "ingested": len(prepared),
        "inserted": inserted,
        "updated": updated,
        "devices": sorted(device_latest.keys()),
        "device_latest": serialized_dev_latest,
        "latest_timestamp": latest_dt.isoformat() if latest_dt else "",
    }


def count_live_telemetry(device_id: str | None = None) -> int:
    """统计 ``scada_telemetry`` 当前实际在库帧数。"""
    try:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            stmt = select(func.count()).select_from(ScadaTelemetry)
            if device_id and device_id.strip():
                stmt = stmt.where(ScadaTelemetry.device_id == device_id.strip())
            return int(db.scalar(stmt) or 0)
    except Exception:
        return 0


def prune_telemetry_older_than(retention_days: int) -> int:
    """按留存天数裁剪早于截止时间的历史 SCADA 帧；``retention_days <= 0`` 时不裁剪。"""
    days = int(retention_days)
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    with _INGEST_LOCK:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            res = db.execute(delete(ScadaTelemetry).where(ScadaTelemetry.timestamp < cutoff))
            return int(res.rowcount or 0)


def delete_device_telemetry(device_id: str) -> int:
    """删除指定设备在 ``scada_telemetry`` 中的全部历史遥测帧。"""
    dev = (device_id or "").strip()
    if not dev:
        return 0
    with _INGEST_LOCK:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            res = db.execute(delete(ScadaTelemetry).where(ScadaTelemetry.device_id == dev))
            return int(res.rowcount or 0)


__all__ = [
    "compute_frame_alarm_and_state",
    "count_live_telemetry",
    "delete_device_telemetry",
    "ingest_scada_frames",
    "parse_flexible_timestamp",
    "prune_telemetry_older_than",
    "validate_frame_values",
]
