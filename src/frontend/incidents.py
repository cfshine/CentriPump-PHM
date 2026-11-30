"""PC 控制台故障/预警持久化存储、自由区间/实时演绎双模时序查询与单机阈值锁存监测。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
from typing import Any
from uuid import uuid4

import pandas as pd
from sqlalchemy import func, select

from rules import thresholds
from rules.safety_notice import TRIP_FLAGS, WARN_FLAGS
from src.frontend.telemetry_store import parse_flexible_timestamp
from src.sub_agents.data_agent.analyzer import _judge_flags, _segment_metrics
from src.sub_agents.data_agent.data_tools import query_scada_telemetry
from src.sub_agents.data_agent.repository import ScadaTelemetry
from src.utils import database as db_mod

INCIDENT_SOURCES = frozenset({"MANUAL_SAFETY", "SUPERVISORY_SYSTEM", "SCADA_MONITOR"})
INCIDENT_SEVERITIES = frozenset({"CRITICAL", "WARNING"})
INCIDENT_STATUSES = frozenset({"OPEN", "ACKNOWLEDGED", "MAINTENANCE_HOLD", "RESOLVED"})


def classify_error_category(source: str, code: str = "", title: str = "") -> str:
    """根据报警来源、规则编码与标题提炼直观的工业错误分类。"""
    src = (source or "").strip().upper()
    c = (code or "").strip().upper()
    t = (title or "").strip()
    if any(k in c for k in ("TEMP", "TAHH", "VIB", "VAHH")) or any(k in t for k in ("温度", "振动", "轴承", "超温", "超振")):
        return "轴承温振异常"
    if any(k in c for k in ("PRESS_IN", "PALL", "CAV")) or any(k in t for k in ("汽蚀", "入口压", "负压", "滤网压差")):
        return "吸入汽蚀风险"
    if any(k in c for k in ("CURRENT", "IAHH", "OVERLOAD")) or any(k in t for k in ("过载", "电流")):
        return "电机过载异常"
    if "SEAL" in c or any(k in t for k in ("机封", "密封", "渗漏")):
        return "机封渗漏异常"
    if any(k in c for k in ("FLOW", "FAL")) or "流量" in t:
        return "水力流量异常"
    if src == "MANUAL_SAFETY":
        return "人工安全上报"
    if src == "SUPERVISORY_SYSTEM":
        return "外部系统联锁"
    return "设备运行异常"

_REL_OFFSET_RE = re.compile(r"^[+-]?(\d+(?:\.\d+)?)\s*([smhd])$", re.IGNORECASE)
_MD_HMS_RE = re.compile(r"^(\d{1,2})-(\d{1,2})[T\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_HMS_ONLY_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_incident_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"inc-{stamp}-{uuid4().hex[:6]}"


def effective_thresholds(overrides: Mapping[str, Any] | None = None) -> dict[str, float]:
    base = {
        "temp_warn": float(thresholds.TEMP_WARN_C),
        "temp_trip": float(thresholds.TEMP_TRIP_C),
        "vib_warn": float(thresholds.VIB_WARN_MM_S),
        "vib_trip": float(thresholds.VIB_TRIP_MM_S),
        "press_in_warn": float(thresholds.PRESS_IN_WARN_MPA),
        "press_in_trip": float(thresholds.PRESS_IN_TRIP_MPA),
        "flow_warn": float(thresholds.FLOW_WARN_LOW_M3H),
        "current_high": float(thresholds.CURRENT_HIGH_A),
        "current_low": float(thresholds.CURRENT_LOW_A),
    }
    if overrides:
        for k, v in overrides.items():
            if k in base and v is not None and v != "":
                base[k] = float(v)
    return base


def _thresholds_dict() -> dict[str, float]:
    return effective_thresholds(None)


def parse_smart_bound(
    raw_bound: str,
    anchor_dt: datetime,
    *,
    prefer_past: bool = False,
) -> datetime:
    """人性化解析时间端点：支持完整 ISO、MM-DD HH:MM、HH:MM[:SS]（跨零点自动回退前一日）及 -6h/-45m 相对偏移。"""
    text = (raw_bound or "").strip()
    if not text:
        raise ValueError("时间端点不能为空")

    m_rel = _REL_OFFSET_RE.match(text)
    if m_rel:
        val = float(m_rel.group(1))
        unit = m_rel.group(2).lower()
        sec = val * {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[unit]
        return (anchor_dt - timedelta(seconds=sec)).replace(microsecond=0)

    m_hms = _HMS_ONLY_RE.match(text)
    if m_hms:
        dt = parse_flexible_timestamp(text, anchor_dt.date())
        if prefer_past and dt > anchor_dt:
            dt = dt - timedelta(days=1)
        return dt

    m_md = _MD_HMS_RE.match(text)
    if m_md:
        month, day = int(m_md.group(1)), int(m_md.group(2))
        hh, mm, ss = int(m_md.group(3)), int(m_md.group(4)), int(m_md.group(5) or "0")
        try:
            dt = datetime(anchor_dt.year, month, day, hh, mm, ss)
        except ValueError as exc:
            raise ValueError(f"日期时间无效：{raw_bound}") from exc
        if prefer_past and dt > anchor_dt + timedelta(days=1):
            dt = dt.replace(year=anchor_dt.year - 1)
        return dt

    return parse_flexible_timestamp(text, anchor_dt.date())


class IncidentStore:
    """持久化存储安全员上报、外部监管报警及实时 SCADA 锁存数值报警，并维护消警水位线。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS plant_incidents (
                    incident_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    code TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    reporter TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    external_ref TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    resolved_at TEXT NOT NULL DEFAULT '',
                    ack_by TEXT NOT NULL DEFAULT '',
                    ack_at TEXT NOT NULL DEFAULT '',
                    resolution_note TEXT NOT NULL DEFAULT '',
                    work_order_id TEXT NOT NULL DEFAULT '',
                    window_start TEXT NOT NULL DEFAULT '',
                    window_end TEXT NOT NULL DEFAULT '',
                    peak_snapshot_json TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cols = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(plant_incidents)").fetchall()
            }
            for col_name in (
                "ack_by",
                "ack_at",
                "resolution_note",
                "work_order_id",
                "window_start",
                "window_end",
                "peak_snapshot_json",
            ):
                if col_name not in cols:
                    conn.execute(
                        f"ALTER TABLE plant_incidents ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''"
                    )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_incidents_status_sev ON plant_incidents (status, severity, updated_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scada_alarm_watermarks (
                    device_id TEXT PRIMARY KEY,
                    resolved_through_ts TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        raw_peak = str(row["peak_snapshot_json"] or "").strip() if "peak_snapshot_json" in keys else ""
        peak_snap: dict[str, Any] | None = None
        if raw_peak:
            try:
                peak_snap = json.loads(raw_peak)
            except json.JSONDecodeError:
                peak_snap = None
        return {
            "incident_id": row["incident_id"],
            "device_id": row["device_id"],
            "source": row["source"],
            "severity": row["severity"],
            "code": row["code"],
            "error_category": classify_error_category(row["source"], row["code"], row["title"]),
            "title": row["title"],
            "detail": row["detail"],
            "reporter": row["reporter"],
            "status": row["status"],
            "external_ref": row["external_ref"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "resolved_at": row["resolved_at"],
            "ack_by": row["ack_by"] if "ack_by" in keys else "",
            "ack_at": row["ack_at"] if "ack_at" in keys else "",
            "resolution_note": row["resolution_note"] if "resolution_note" in keys else "",
            "work_order_id": row["work_order_id"] if "work_order_id" in keys else "",
            "window_start": row["window_start"] if "window_start" in keys else "",
            "window_end": row["window_end"] if "window_end" in keys else "",
            "peak_snapshot": peak_snap,
            "lookback_minutes": 30,
        }

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        inc = (incident_id or "").strip()
        if not inc:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM plant_incidents WHERE incident_id = ?",
                (inc,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def get_scada_watermark(self, device_id: str) -> str:
        dev = (device_id or "").strip()
        if not dev:
            return ""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT resolved_through_ts FROM scada_alarm_watermarks WHERE device_id = ?",
                (dev,),
            ).fetchone()
            return str(row[0] or "") if row else ""

    def set_scada_watermark(self, device_id: str, resolved_through_ts: str) -> None:
        dev = (device_id or "").strip()
        ts = (resolved_through_ts or "").strip()
        if not dev or not ts:
            return
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scada_alarm_watermarks (device_id, resolved_through_ts, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    resolved_through_ts = excluded.resolved_through_ts,
                    updated_at = excluded.updated_at
                """,
                (dev, ts, now),
            )
            conn.commit()

    def clear_scada_watermark(self, device_id: str) -> None:
        dev = (device_id or "").strip()
        if not dev:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM scada_alarm_watermarks WHERE device_id = ?", (dev,))
            conn.commit()

    def has_maintenance_hold(self, device_id: str) -> bool:
        dev = (device_id or "").strip()
        if not dev:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM plant_incidents WHERE device_id = ? AND status = 'MAINTENANCE_HOLD' LIMIT 1",
                (dev,),
            ).fetchone()
            return row is not None

    def has_active_or_held_scada_incident(self, device_id: str) -> bool:
        """检查设备是否仍有未消除（含待维修屏蔽）的 SCADA 系统报警。"""
        dev = (device_id or "").strip()
        if not dev:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM plant_incidents
                WHERE device_id = ? AND source = 'SCADA_MONITOR'
                  AND status IN ('OPEN', 'ACKNOWLEDGED', 'MAINTENANCE_HOLD')
                LIMIT 1
                """,
                (dev,),
            ).fetchone()
            return row is not None

    def resolve_open_scada_incident(
        self,
        device_id: str,
        *,
        resolved_through_ts: str = "",
        note: str = "系统监测参数已恢复正常，自动消除",
    ) -> list[dict[str, Any]]:
        """系统自动报警在实时数值恢复正常后自动消除（含已挂待维修屏蔽的系统报警，消除后保留历史记录）。"""
        dev = (device_id or "").strip()
        if not dev:
            return []
        now = _utc_now_iso()
        resolved_rows: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM plant_incidents
                WHERE device_id = ? AND source = 'SCADA_MONITOR' AND status IN ('OPEN', 'ACKNOWLEDGED', 'MAINTENANCE_HOLD')
                """,
                (dev,),
            ).fetchall()
            if rows:
                conn.execute(
                    """
                    UPDATE plant_incidents
                    SET status = 'RESOLVED',
                        updated_at = ?,
                        resolved_at = ?,
                        ack_by = CASE WHEN ack_by = '' THEN '系统自动监测' ELSE ack_by END,
                        ack_at = CASE WHEN ack_at = '' THEN ? ELSE ack_at END,
                        resolution_note = ?
                    WHERE device_id = ? AND source = 'SCADA_MONITOR' AND status IN ('OPEN', 'ACKNOWLEDGED', 'MAINTENANCE_HOLD')
                    """,
                    (now, now, now, note.strip(), dev),
                )
                conn.commit()
                for old in rows:
                    refreshed = conn.execute(
                        "SELECT * FROM plant_incidents WHERE incident_id = ?",
                        (old["incident_id"],),
                    ).fetchone()
                    if refreshed is not None:
                        resolved_rows.append(self._row_to_dict(refreshed))
        if resolved_through_ts:
            self.set_scada_watermark(dev, resolved_through_ts)
        return resolved_rows

    def upsert_scada_monitor_incident(
        self,
        *,
        device_id: str,
        severity: str,
        code: str,
        title: str,
        detail: str,
        window_start: str,
        window_end: str,
        peak_snapshot: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str]:
        """创建或原地更新该设备未消除的 SCADA 锁存数值报警，返回 (记录字典, 跃迁动作)。"""
        dev = device_id.strip()
        sev = severity.strip().upper()
        now = _utc_now_iso()
        snap_json = json.dumps(peak_snapshot, ensure_ascii=False) if peak_snapshot else ""
        ext_ref = f"SCADA_LATCH:{dev}"

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                """
                SELECT * FROM plant_incidents
                WHERE device_id = ? AND source = 'SCADA_MONITOR' AND status != 'RESOLVED'
                ORDER BY updated_at DESC LIMIT 1
                """,
                (dev,),
            ).fetchone()
            if existing is not None:
                prev_sev = str(existing["severity"] or "WARNING")
                eff_sev = "CRITICAL" if ("CRITICAL" in (prev_sev, sev)) else "WARNING"
                transition = "ESCALATED" if (prev_sev != "CRITICAL" and eff_sev == "CRITICAL") else "UPDATED"
                eff_start = str(existing["window_start"] or window_start)
                conn.execute(
                    """
                    UPDATE plant_incidents
                    SET severity = ?, code = ?, title = ?, detail = ?,
                        window_start = ?, window_end = ?, peak_snapshot_json = ?, updated_at = ?
                    WHERE incident_id = ?
                    """,
                    (
                        eff_sev,
                        code.strip(),
                        title.strip(),
                        detail.strip(),
                        eff_start,
                        window_end,
                        snap_json,
                        now,
                        existing["incident_id"],
                    ),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM plant_incidents WHERE incident_id = ?",
                    (existing["incident_id"],),
                ).fetchone()
                return self._row_to_dict(updated), transition

            incident_id = _new_incident_id()
            conn.execute(
                """
                INSERT INTO plant_incidents (
                    incident_id, device_id, source, severity, code, title, detail,
                    reporter, status, external_ref, created_at, updated_at, resolved_at,
                    window_start, window_end, peak_snapshot_json
                ) VALUES (?, ?, 'SCADA_MONITOR', ?, ?, ?, ?, 'SCADA 规则实时扫描', 'OPEN', ?, ?, ?, '', ?, ?, ?)
                """,
                (
                    incident_id,
                    dev,
                    sev,
                    code.strip(),
                    title.strip(),
                    detail.strip(),
                    ext_ref,
                    now,
                    now,
                    window_start,
                    window_end,
                    snap_json,
                ),
            )
            conn.commit()
            created = conn.execute(
                "SELECT * FROM plant_incidents WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()
            return self._row_to_dict(created), "CREATED"

    def ingest_or_create(
        self,
        *,
        device_id: str,
        source: str,
        severity: str,
        title: str,
        code: str = "",
        detail: str = "",
        reporter: str = "",
        external_ref: str = "",
    ) -> dict[str, Any]:
        src = source.strip().upper()
        sev = severity.strip().upper()
        if src not in INCIDENT_SOURCES:
            raise ValueError(f"不支持的报警来源: {source}")
        if sev not in INCIDENT_SEVERITIES:
            raise ValueError(f"不支持的报警级别: {severity}")
        dev = device_id.strip()
        ttl = title.strip()
        if not dev or not ttl:
            raise ValueError("设备位号与报警标题不能为空")

        ext = external_ref.strip()
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            if ext:
                existing = conn.execute(
                    """
                    SELECT * FROM plant_incidents
                    WHERE external_ref = ? AND status != 'RESOLVED'
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (ext,),
                ).fetchone()
                if existing is not None:
                    conn.execute(
                        """
                        UPDATE plant_incidents
                        SET device_id = ?, source = ?, severity = ?, code = ?, title = ?,
                            detail = ?, reporter = ?, updated_at = ?
                        WHERE incident_id = ?
                        """,
                        (
                            dev,
                            src,
                            sev,
                            code.strip(),
                            ttl,
                            detail.strip(),
                            reporter.strip(),
                            now,
                            existing["incident_id"],
                        ),
                    )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM plant_incidents WHERE incident_id = ?",
                        (existing["incident_id"],),
                    ).fetchone()
                    return self._row_to_dict(updated)

            incident_id = _new_incident_id()
            conn.execute(
                """
                INSERT INTO plant_incidents (
                    incident_id, device_id, source, severity, code, title, detail,
                    reporter, status, external_ref, created_at, updated_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, '')
                """,
                (
                    incident_id,
                    dev,
                    src,
                    sev,
                    code.strip(),
                    ttl,
                    detail.strip(),
                    reporter.strip(),
                    ext,
                    now,
                    now,
                ),
            )
            conn.commit()
            created = conn.execute(
                "SELECT * FROM plant_incidents WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()
            return self._row_to_dict(created)

    def update_status(
        self,
        incident_id: str,
        status: str,
        *,
        actor: str = "",
        note: str = "",
        work_order_id: str = "",
    ) -> dict[str, Any] | None:
        target_status = status.strip().upper()
        if target_status not in INCIDENT_STATUSES:
            raise ValueError(f"不支持的处置状态: {status}")
        now = _utc_now_iso()
        cleaned_actor = actor.strip()
        cleaned_note = note.strip()
        cleaned_wo = work_order_id.strip().upper()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM plant_incidents WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()
            if existing is None:
                return None

            ack_by = str(existing["ack_by"] or "")
            ack_at = str(existing["ack_at"] or "")
            resolved_at = str(existing["resolved_at"] or "")
            resolution_note = str(existing["resolution_note"] or "")
            saved_wo = str(existing["work_order_id"] or "")

            if target_status == "ACKNOWLEDGED":
                ack_by = cleaned_actor or ack_by or "控制台值班员"
                ack_at = now
                resolved_at = ""
                if cleaned_note:
                    resolution_note = cleaned_note
                if cleaned_wo:
                    saved_wo = cleaned_wo
            elif target_status == "RESOLVED":
                if not ack_at and cleaned_actor:
                    ack_by = cleaned_actor
                    ack_at = now
                elif cleaned_actor:
                    ack_by = cleaned_actor
                resolved_at = now
                if cleaned_note:
                    resolution_note = cleaned_note
                if cleaned_wo:
                    saved_wo = cleaned_wo
            else:
                resolved_at = ""

            conn.execute(
                """
                UPDATE plant_incidents
                SET status = ?, updated_at = ?, resolved_at = ?,
                    ack_by = ?, ack_at = ?, resolution_note = ?, work_order_id = ?
                WHERE incident_id = ?
                """,
                (
                    target_status,
                    now,
                    resolved_at,
                    ack_by,
                    ack_at,
                    resolution_note,
                    saved_wo,
                    incident_id,
                ),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM plant_incidents WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()
            return self._row_to_dict(updated)

    def list_incidents(self, *, include_resolved: bool = False) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if include_resolved:
                rows = conn.execute(
                    """
                    SELECT * FROM plant_incidents
                    ORDER BY CASE status WHEN 'OPEN' THEN 0 WHEN 'ACKNOWLEDGED' THEN 1 WHEN 'MAINTENANCE_HOLD' THEN 2 ELSE 3 END,
                             CASE severity WHEN 'CRITICAL' THEN 0 ELSE 1 END,
                             updated_at DESC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM plant_incidents
                    WHERE status != 'RESOLVED'
                    ORDER BY CASE status WHEN 'OPEN' THEN 0 WHEN 'ACKNOWLEDGED' THEN 1 ELSE 2 END,
                             CASE severity WHEN 'CRITICAL' THEN 0 ELSE 1 END,
                             updated_at DESC
                    """
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]


def resolve_end_and_lookback(
    min_dt: datetime,
    max_dt: datetime,
    *,
    end_time: str = "",
    lookback_minutes: int = 30,
) -> tuple[datetime, datetime, bool]:
    """根据在库真实边界解析回溯时间窗：end_time 留空时取实时表最新入库时刻 max_dt。"""
    cleaned_end = end_time.strip()
    if cleaned_end:
        end_dt = parse_smart_bound(cleaned_end, max_dt, prefer_past=True)
        is_live = False
    else:
        end_dt = max_dt
        is_live = True
    start_dt = max(min_dt, end_dt - timedelta(minutes=max(1, int(lookback_minutes))))
    return start_dt, end_dt, is_live


def resolve_series_window(
    min_dt: datetime,
    max_dt: datetime,
    *,
    mode: str = "",
    start_time: str = "",
    end_time: str = "",
    lookback_minutes: int | None = None,
    exact_window: bool = False,
) -> tuple[datetime, datetime, bool, str]:
    """统一解析实时演绎（live）与区间查看（inspect）双模式查询边界。"""
    raw_mode = (mode or "").strip().lower()
    s_raw = (start_time or "").strip()
    e_raw = (end_time or "").strip()

    if raw_mode not in ("live", "inspect"):
        if e_raw or exact_window:
            raw_mode = "inspect"
        else:
            raw_mode = "live"

    if raw_mode == "live" and not exact_window:
        end_dt = max_dt
        if s_raw:
            start_dt = parse_smart_bound(s_raw, end_dt, prefer_past=True)
            if start_dt > end_dt:
                raise ValueError("演绎模式的左端点时刻不能晚于当前最新时刻")
        elif lookback_minutes is not None:
            start_dt = max(min_dt, end_dt - timedelta(minutes=max(1, int(lookback_minutes))))
        else:
            start_dt = max(min_dt, end_dt - timedelta(minutes=30))
        return start_dt, end_dt, True, "live"

    # inspect（精确自由范围查看：允许落于在库边界之外，无数据区间保留为空白背景）
    end_dt = parse_smart_bound(e_raw, max_dt, prefer_past=not exact_window) if e_raw else max_dt
    if s_raw:
        start_dt = parse_smart_bound(s_raw, end_dt, prefer_past=not exact_window)
    elif lookback_minutes is not None:
        ref = end_dt - timedelta(minutes=max(1, int(lookback_minutes)))
        start_dt = ref if exact_window else max(min_dt, ref)
    else:
        start_dt = min_dt

    if end_dt < start_dt:
        raise ValueError("查看模式的右端点不能早于左端点")
    return start_dt, end_dt, False, "inspect"


def list_scada_devices(*, csv_fallback: str = "") -> list[dict[str, Any]]:
    """枚举当前 SCADA 实时库内全部可查设备位号、实际入库帧数、时间跨度与最新帧快照。"""
    devices: list[dict[str, Any]] = []
    try:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            rows = db.execute(
                select(
                    ScadaTelemetry.device_id,
                    func.count(ScadaTelemetry.id),
                    func.min(ScadaTelemetry.timestamp),
                    func.max(ScadaTelemetry.timestamp),
                )
                .group_by(ScadaTelemetry.device_id)
                .order_by(ScadaTelemetry.device_id.asc())
            ).all()
            for dev_id, count, min_dt, max_dt in rows:
                if min_dt is None or max_dt is None:
                    continue
                latest_row = db.scalars(
                    select(ScadaTelemetry)
                    .where(ScadaTelemetry.device_id == dev_id)
                    .order_by(ScadaTelemetry.timestamp.desc())
                    .limit(1)
                ).first()
                latest_snap = None
                if latest_row is not None:
                    ts_iso = latest_row.timestamp.isoformat()
                    latest_snap = {
                        "ts": ts_iso,
                        "hms": ts_iso[11:19],
                        "flow": round(float(latest_row.flow_rate), 2),
                        "press_out": round(float(latest_row.press_out), 3),
                        "press_in": round(float(latest_row.press_in), 3),
                        "temp_de": round(float(latest_row.temp_de), 1),
                        "temp_nde": round(float(latest_row.temp_nde), 1),
                        "vib_de": round(float(latest_row.vib_rms_de), 2),
                        "vib_nde": round(float(latest_row.vib_rms_nde), 2),
                        "current": round(float(latest_row.motor_current), 2),
                        "state": latest_row.operating_state.value,
                        "alarm": latest_row.alarm_code or "NONE",
                    }
                devices.append(
                    {
                        "device_id": dev_id,
                        "point_count": int(count),
                        "min_time": min_dt.isoformat(),
                        "max_time": max_dt.isoformat(),
                        "latest_state": latest_row.operating_state.value if latest_row else "UNKNOWN",
                        "latest_alarm": latest_row.alarm_code if latest_row else "NONE",
                        "latest_point": latest_snap,
                        "source": "sqlite",
                    }
                )
    except Exception:
        devices = []

    if not devices and csv_fallback and Path(csv_fallback).is_file():
        df = pd.read_csv(csv_fallback, keep_default_na=False)
        if not df.empty:
            df["ts_dt"] = pd.to_datetime(df["timestamp"])
            for dev_id, grp in df.groupby("device_id"):
                grp_sorted = grp.sort_values("ts_dt")
                min_dt = grp_sorted["ts_dt"].iloc[0].to_pydatetime()
                max_dt = grp_sorted["ts_dt"].iloc[-1].to_pydatetime()
                last_row = grp_sorted.iloc[-1]
                devices.append(
                    {
                        "device_id": str(dev_id),
                        "point_count": int(len(grp_sorted)),
                        "min_time": min_dt.isoformat(),
                        "max_time": max_dt.isoformat(),
                        "latest_state": str(last_row["operating_state"]),
                        "latest_alarm": str(last_row["alarm_code"]),
                        "latest_point": _format_record_point(last_row.to_dict()),
                        "source": "csv",
                    }
                )
    devices.sort(key=lambda d: d["device_id"])
    return devices


def _query_timeline_anomaly_spans(device_id: str, min_iso: str, max_iso: str) -> list[dict[str, str]]:
    """提取全库时间轴上存在非 NORMAL 异常报警的压缩区间段，供前端概览轴渲染刻度标记。"""
    try:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            rows = db.execute(
                select(ScadaTelemetry.timestamp, ScadaTelemetry.operating_state, ScadaTelemetry.alarm_code)
                .where(
                    ScadaTelemetry.device_id == device_id,
                    ScadaTelemetry.operating_state != "NORMAL",
                )
                .order_by(ScadaTelemetry.timestamp.asc())
                .limit(4000)
            ).all()
        if not rows:
            return []
        spans: list[dict[str, str]] = []
        cur_start: datetime | None = None
        cur_end: datetime | None = None
        cur_sev = "WARNING"
        for ts_dt, op_state, alarm_code in rows:
            st_val = op_state.value if hasattr(op_state, "value") else str(op_state)
            ac = str(alarm_code or "")
            sev = (
                "CRITICAL"
                if ("TAHH" in ac or "VAHH" in ac or "PALL" in ac or "IAHH" in ac or st_val in ("TRIP_SHUTDOWN", "CRITICAL_CAVITATION"))
                else "WARNING"
            )
            if cur_start is None:
                cur_start = ts_dt
                cur_end = ts_dt
                cur_sev = sev
            elif cur_end is not None and (ts_dt - cur_end).total_seconds() <= 60:
                cur_end = ts_dt
                if sev == "CRITICAL":
                    cur_sev = "CRITICAL"
            else:
                spans.append({"start": cur_start.isoformat(), "end": cur_end.isoformat(), "severity": cur_sev})
                cur_start = ts_dt
                cur_end = ts_dt
                cur_sev = sev
        if cur_start is not None and cur_end is not None:
            spans.append({"start": cur_start.isoformat(), "end": cur_end.isoformat(), "severity": cur_sev})
        return spans[:60]
    except Exception:
        del min_iso, max_iso
        return []


def _analyze_records_rules(records: list[dict[str, Any]]) -> list[str]:
    if not records:
        return []
    df = pd.DataFrame(records)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values("timestamp").reset_index(drop=True)
    state_series = df["operating_state"].astype(str)
    seg_ids = (state_series != state_series.shift()).cumsum()
    phases: list[dict[str, Any]] = []
    for _, grp in df.groupby(seg_ids, sort=False):
        metrics = _segment_metrics(grp)
        metrics["state"] = str(grp["operating_state"].iloc[0])
        phases.append(metrics)
    return _judge_flags(phases)


def _rule_severity(code: str) -> str:
    if code in TRIP_FLAGS:
        return "CRITICAL"
    return "WARNING"


def _format_record_point(r: dict[str, Any]) -> dict[str, Any]:
    ts_str = str(r["timestamp"])
    return {
        "ts": ts_str,
        "t": ts_str[5:19].replace("T", " "),
        "hms": ts_str[11:19],
        "flow": round(float(r["flow_rate"]), 2),
        "press_out": round(float(r["press_out"]), 3),
        "press_in": round(float(r["press_in"]), 3),
        "temp_de": round(float(r["temp_de"]), 1),
        "temp_nde": round(float(r["temp_nde"]), 1),
        "vib_de": round(float(r["vib_rms_de"]), 2),
        "vib_nde": round(float(r["vib_rms_nde"]), 2),
        "current": round(float(r["motor_current"]), 2),
        "state": str(r["operating_state"]),
        "alarm": str(r.get("alarm_code", "NONE")),
    }


def _aligned_m4_downsample_records(items: list[dict[str, Any]], *, max_points: int = 1200) -> list[dict[str, Any]]:
    """绝对整点对齐 M4 降采样：消除滑窗奇偶帧抽取导致的整条历史曲线来回闪烁。"""
    if len(items) <= max_points:
        return items
    t0 = datetime.fromisoformat(items[0]["ts"]).timestamp()
    t1 = datetime.fromisoformat(items[-1]["ts"]).timestamp()
    span_sec = max(1.0, t1 - t0)
    bucket_sec = 3600
    for candidate in (2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600):
        if span_sec / candidate <= 260:
            bucket_sec = candidate
            break

    buckets: list[list[dict[str, Any]]] = []
    cur_id: int | None = None
    for pt in items:
        bid = int(datetime.fromisoformat(pt["ts"]).timestamp() // bucket_sec)
        if bid != cur_id:
            buckets.append([pt])
            cur_id = bid
        else:
            buckets[-1].append(pt)

    out: list[dict[str, Any]] = []
    for grp in buckets:
        n = len(grp)
        if n <= 4:
            out.extend(grp)
            continue
        pick = {
            0,
            n - 1,
            min(range(n), key=lambda i: grp[i]["temp_de"]),
            max(range(n), key=lambda i: grp[i]["temp_de"]),
            max(range(n), key=lambda i: grp[i]["vib_de"]),
            min(range(n), key=lambda i: grp[i]["press_in"]),
        }
        for idx in sorted(pick):
            out.append(grp[idx])
    return out


def query_scada_frames_after(device_id: str, after_ts: str = "", *, limit: int = 60) -> list[dict[str, Any]]:
    """查询严格晚于 after_ts 的真实新帧，供 SSE 增量流消费。"""
    dev = (device_id or "").strip()
    if not dev:
        return []
    lim = max(1, min(300, int(limit)))
    try:
        db_mod.initialize_database()
        with db_mod.get_db_session() as db:
            stmt = select(ScadaTelemetry).where(ScadaTelemetry.device_id == dev)
            if after_ts.strip():
                after_dt = parse_flexible_timestamp(after_ts.strip())
                stmt = stmt.where(ScadaTelemetry.timestamp > after_dt).order_by(ScadaTelemetry.timestamp.asc()).limit(lim)
                rows = db.scalars(stmt).all()
            else:
                stmt = stmt.order_by(ScadaTelemetry.timestamp.desc()).limit(1)
                rows = list(reversed(db.scalars(stmt).all()))
            out: list[dict[str, Any]] = []
            for r in rows:
                ts_iso = r.timestamp.isoformat()
                out.append(
                    {
                        "ts": ts_iso,
                        "t": ts_iso[5:19].replace("T", " "),
                        "hms": ts_iso[11:19],
                        "flow": round(float(r.flow_rate), 2),
                        "press_out": round(float(r.press_out), 3),
                        "press_in": round(float(r.press_in), 3),
                        "temp_de": round(float(r.temp_de), 1),
                        "temp_nde": round(float(r.temp_nde), 1),
                        "vib_de": round(float(r.vib_rms_de), 2),
                        "vib_nde": round(float(r.vib_rms_nde), 2),
                        "current": round(float(r.motor_current), 2),
                        "state": r.operating_state.value,
                    }
                )
            return out
    except Exception:
        return []


def query_device_scada_series(
    device_id: str,
    start_time: str = "",
    end_time: str = "",
    *,
    mode: str = "",
    lookback_minutes: int | None = None,
    threshold_overrides: Mapping[str, Any] | None = None,
    csv_fallback: str = "",
    force_csv: bool = False,
    max_buckets: int = 1200,
    exact_window: bool = False,
) -> dict[str, Any]:
    """查询指定设备在实时演绎（live）或区间查看（inspect）模式下的多通道曲线、全库边界与异常标记。"""
    if force_csv and csv_fallback:
        dev_meta = next(
            (d for d in list_scada_devices(csv_fallback="") if d["device_id"] == device_id and d["source"] == "csv"),
            None,
        )
        if dev_meta is None:
            devices = []
            df_csv = pd.read_csv(csv_fallback, keep_default_na=False)
            if not df_csv.empty:
                df_csv["ts_dt"] = pd.to_datetime(df_csv["timestamp"])
                for dev_id, grp in df_csv.groupby("device_id"):
                    grp_sorted = grp.sort_values("ts_dt")
                    min_d = grp_sorted["ts_dt"].iloc[0].to_pydatetime()
                    max_d = grp_sorted["ts_dt"].iloc[-1].to_pydatetime()
                    devices.append(
                        {
                            "device_id": str(dev_id),
                            "point_count": int(len(grp_sorted)),
                            "min_time": min_d.isoformat(),
                            "max_time": max_d.isoformat(),
                            "source": "csv",
                        }
                    )
            dev_meta = next((d for d in devices if d["device_id"] == device_id), None)
    else:
        devices = list_scada_devices(csv_fallback=csv_fallback)
        dev_meta = next((d for d in devices if d["device_id"] == device_id), None)
    if dev_meta is None:
        if exact_window and start_time and end_time:
            now_anchor = datetime.now()
            s_dt = parse_smart_bound(start_time, now_anchor, prefer_past=False)
            e_dt = parse_smart_bound(end_time, now_anchor, prefer_past=False)
            if e_dt < s_dt:
                raise ValueError("查看模式的右端点不能早于左端点")
            return {
                "device_id": device_id,
                "mode": "inspect",
                "start_time": s_dt.isoformat(),
                "end_time": e_dt.isoformat(),
                "lookback_minutes": max(1, round((e_dt - s_dt).total_seconds() / 60)),
                "span_minutes": max(1, round((e_dt - s_dt).total_seconds() / 60)),
                "is_live": False,
                "device_bounds": {"min_time": "", "max_time": "", "total_points": 0},
                "timeline_anomalies": [],
                "raw_points": 0,
                "latest_point": None,
                "summary": {},
                "rule_hits": [],
                "thresholds": effective_thresholds(threshold_overrides),
                "series": [],
            }
        raise LookupError(f"未找到设备位号：{device_id}")

    min_dt = datetime.fromisoformat(dev_meta["min_time"])
    max_dt = datetime.fromisoformat(dev_meta["max_time"])
    th_map = effective_thresholds(threshold_overrides)
    bounds_info = {
        "min_time": dev_meta["min_time"],
        "max_time": dev_meta["max_time"],
        "total_points": int(dev_meta.get("point_count") or 0),
    }

    start_dt, end_dt, is_live, resolved_mode = resolve_series_window(
        min_dt,
        max_dt,
        mode=mode,
        start_time=start_time,
        end_time=end_time,
        lookback_minutes=lookback_minutes,
        exact_window=exact_window,
    )
    resolved_start = start_dt.isoformat()
    resolved_end = end_dt.isoformat()
    span_minutes = max(1, round((end_dt - start_dt).total_seconds() / 60))

    use_csv = csv_fallback if dev_meta["source"] == "csv" else ""
    records = query_scada_telemetry(
        device_id,
        resolved_start,
        resolved_end,
        csv_path=use_csv,
    )
    anomaly_spans = _query_timeline_anomaly_spans(device_id, dev_meta["min_time"], dev_meta["max_time"]) if not use_csv else []

    if not records:
        return {
            "device_id": device_id,
            "mode": resolved_mode,
            "start_time": resolved_start,
            "end_time": resolved_end,
            "lookback_minutes": lookback_minutes or span_minutes,
            "span_minutes": span_minutes,
            "is_live": is_live,
            "device_bounds": bounds_info,
            "timeline_anomalies": anomaly_spans,
            "raw_points": 0,
            "latest_point": dev_meta.get("latest_point"),
            "summary": {},
            "rule_hits": [],
            "thresholds": th_map,
            "series": [],
        }

    df = pd.DataFrame(records)
    raw_count = len(df)
    flags = _evaluate_threshold_codes(records, th_map)
    rule_hits = [
        {
            "code": code,
            "label": thresholds.RULE_CATALOG.get(code, {}).get("label", code),
            "source": thresholds.RULE_CATALOG.get(code, {}).get("source", ""),
            "severity": _rule_severity(code),
        }
        for code in flags
    ]

    latest_point = _format_record_point(records[-1])

    formatted_all = [
        {k: v for k, v in _format_record_point(r).items() if k != "alarm"}
        for r in records
    ]
    sampled = _aligned_m4_downsample_records(formatted_all, max_points=max_buckets)

    alarms = sorted(
        {
            code.strip()
            for raw_code in df["alarm_code"].astype(str)
            for code in raw_code.split(";")
            if code.strip() and code.strip() != "NONE"
        }
    )

    return {
        "device_id": device_id,
        "mode": resolved_mode,
        "start_time": resolved_start,
        "end_time": resolved_end,
        "lookback_minutes": lookback_minutes or span_minutes,
        "span_minutes": span_minutes,
        "is_live": is_live,
        "device_bounds": bounds_info,
        "timeline_anomalies": anomaly_spans,
        "raw_points": raw_count,
        "latest_point": latest_point,
        "summary": {
            "avg_flow": round(float(df["flow_rate"].mean()), 2),
            "avg_press_out": round(float(df["press_out"].mean()), 3),
            "min_press_in": round(float(df["press_in"].min()), 3),
            "max_temp_de": round(float(df["temp_de"].max()), 1),
            "max_temp_nde": round(float(df["temp_nde"].max()), 1),
            "max_vib_de": round(float(df["vib_rms_de"].max()), 2),
            "max_vib_nde": round(float(df["vib_rms_nde"].max()), 2),
            "max_current": round(float(df["motor_current"].max()), 2),
            "alarms": alarms,
            "latest_state": str(df["operating_state"].iloc[-1]),
        },
        "rule_hits": rule_hits,
        "thresholds": th_map,
        "series": sampled,
    }


def _evaluate_threshold_codes(records: list[dict[str, Any]], th: Mapping[str, float]) -> list[str]:
    if not records:
        return []
    has_custom = any(abs(float(th[k]) - float(_thresholds_dict()[k])) > 1e-6 for k in th)
    flags = [] if has_custom else list(_analyze_records_rules(records))

    max_temp_de = max(float(r["temp_de"]) for r in records)
    max_temp_nde = max(float(r["temp_nde"]) for r in records)
    max_vib_de = max(float(r["vib_rms_de"]) for r in records)
    max_vib_nde = max(float(r["vib_rms_nde"]) for r in records)
    min_press_in = min(float(r["press_in"]) for r in records)
    active_rows = [r for r in records if str(r.get("operating_state")) != "TRIP_SHUTDOWN"]
    min_active_flow = min((float(r["flow_rate"]) for r in active_rows), default=100.0)
    max_active_cur = max((float(r["motor_current"]) for r in active_rows), default=0.0)

    def _add(code: str) -> None:
        if code not in flags:
            flags.append(code)

    if max_temp_de >= th["temp_trip"]:
        _add("BEARING_TEMP_DE_TRIP")
    elif max_temp_de >= th["temp_warn"]:
        _add("BEARING_TEMP_DE_WARN")

    if max_temp_nde >= th["temp_trip"]:
        _add("BEARING_TEMP_NDE_TRIP")
    elif max_temp_nde >= th["temp_warn"]:
        _add("BEARING_TEMP_NDE_WARN")

    if max_vib_de >= th["vib_trip"]:
        _add("VIB_DE_TRIP")
    elif max_vib_de >= th["vib_warn"]:
        _add("VIB_DE_WARN")

    if max_vib_nde >= th["vib_trip"]:
        _add("VIB_NDE_TRIP")
    elif max_vib_nde >= th["vib_warn"]:
        _add("VIB_NDE_WARN")

    if min_press_in <= th["press_in_trip"]:
        _add("PRESS_IN_TRIP")
    elif min_press_in <= th["press_in_warn"]:
        _add("PRESS_IN_WARN")

    if active_rows and min_active_flow < th["flow_warn"]:
        _add("FLOW_LOW_WARN")
    if active_rows and max_active_cur >= th["current_high"]:
        _add("CURRENT_OVERLOAD_WARN")

    return flags


def _evaluate_records_alert(
    dev_id: str,
    records: list[dict[str, Any]],
    *,
    th: Mapping[str, float] | None = None,
) -> dict[str, Any] | None:
    if not records:
        return None
    eff_th = effective_thresholds(th)
    flags = _evaluate_threshold_codes(records, eff_th)
    trip_hits = [f for f in flags if f in TRIP_FLAGS]
    warn_hits = [f for f in flags if f in WARN_FLAGS]
    if not trip_hits and not warn_hits:
        return None

    latest = records[-1]
    max_temp_de = max(float(r["temp_de"]) for r in records)
    max_temp_nde = max(float(r["temp_nde"]) for r in records)
    max_vib_de = max(float(r["vib_rms_de"]) for r in records)
    max_vib_nde = max(float(r["vib_rms_nde"]) for r in records)
    min_press_in = min(float(r["press_in"]) for r in records)
    max_current = max(float(r["motor_current"]) for r in records)
    min_flow = min(float(r["flow_rate"]) for r in records)

    win_start = str(records[0]["timestamp"])
    win_end = str(records[-1]["timestamp"])
    severity = "CRITICAL" if trip_hits else "WARNING"
    primary_codes = trip_hits if trip_hits else warn_hits
    labels = [thresholds.RULE_CATALOG.get(c, {}).get("label", c) for c in primary_codes]
    detail_parts = [
        f"触发窗口 {win_start[11:19]}–{win_end[11:19]}（{len(records)} 帧）",
        f"驱端温峰值 {max_temp_de:.1f}℃",
        f"驱端振峰值 {max_vib_de:.2f} mm/s",
        f"入口压谷值 {min_press_in:.3f} MPa",
        f"触发末态 {latest['operating_state']}",
    ]
    peak_snapshot = {
        "window_start": win_start,
        "window_end": win_end,
        "frame_count": len(records),
        "max_temp_de": round(max_temp_de, 1),
        "max_temp_nde": round(max_temp_nde, 1),
        "max_vib_de": round(max_vib_de, 2),
        "max_vib_nde": round(max_vib_nde, 2),
        "min_press_in": round(min_press_in, 3),
        "min_flow": round(min_flow, 2),
        "max_current": round(max_current, 2),
        "rules": [
            {
                "code": c,
                "label": thresholds.RULE_CATALOG.get(c, {}).get("label", c),
                "source": thresholds.RULE_CATALOG.get(c, {}).get("source", ""),
            }
            for c in primary_codes
        ],
    }
    return {
        "device_id": dev_id,
        "severity": severity,
        "code": "+".join(primary_codes[:3]),
        "title": f"SCADA 监测命中：{'、'.join(labels[:3])}",
        "detail": "；".join(detail_parts),
        "window_start": win_start,
        "window_end": win_end,
        "peak_snapshot": peak_snapshot,
    }


def evaluate_and_latch_scada_incidents(
    incident_store: IncidentStore,
    *,
    target_devices: Sequence[str] | None = None,
    device_configs: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[tuple[dict[str, Any], str]]:
    """扫描各设备实时尾帧：越限即触发/更新报警，实时恢复稳态后自动消除；待维修屏蔽与挂牌设备抑制报警。"""
    transitions: list[tuple[dict[str, Any], str]] = []
    devices = list_scada_devices(csv_fallback="")
    allow_set = {d.strip() for d in target_devices if d.strip()} if target_devices is not None else None

    for dev in devices:
        dev_id = dev["device_id"]
        if allow_set is not None and dev_id not in allow_set:
            continue
        cfg = (device_configs or {}).get(dev_id, {})
        op_mode = str(cfg.get("operational_mode") or "ACTIVE").upper()
        if op_mode in ("MAINTENANCE", "STANDBY"):
            continue
        is_held = incident_store.has_maintenance_hold(dev_id)
        has_scada = incident_store.has_active_or_held_scada_incident(dev_id)

        min_dt = datetime.fromisoformat(dev["min_time"])
        max_dt = datetime.fromisoformat(dev["max_time"])
        watermark_iso = incident_store.get_scada_watermark(dev_id)

        base_start_dt = max(min_dt, max_dt - timedelta(minutes=30))
        use_watermark = False
        if watermark_iso:
            try:
                wm_dt = datetime.fromisoformat(watermark_iso)
                if max_dt <= wm_dt and not has_scada:
                    continue
                if max_dt > wm_dt:
                    use_watermark = True
                    if wm_dt > base_start_dt:
                        base_start_dt = wm_dt
            except ValueError:
                use_watermark = False

        records = query_scada_telemetry(dev_id, base_start_dt.isoformat(), max_dt.isoformat(), csv_path="")
        if use_watermark:
            records = [r for r in records if str(r["timestamp"]) > watermark_iso]
        if not records:
            continue

        # 仅依据最新 3 秒内（或最新单点）判断当前是处于报警还是已恢复稳态
        tail_records = [
            r
            for r in records
            if (max_dt - datetime.fromisoformat(str(r["timestamp"]))).total_seconds() <= 3.0
        ]
        if not tail_records:
            tail_records = records[-1:]

        detected = _evaluate_records_alert(dev_id, tail_records, th=cfg.get("threshold_overrides"))
        latest_state = str(tail_records[-1].get("operating_state") or "NORMAL")
        if detected is not None:
            # 待维修屏蔽期间只抑制新发/升级 SCADA 报警，不阻断恢复后的自动消除
            if not is_held and (not watermark_iso or str(tail_records[-1]["timestamp"]) > watermark_iso):
                saved, action = incident_store.upsert_scada_monitor_incident(**detected)
                transitions.append((saved, action))
        elif latest_state == "NORMAL":
            auto_resolved = incident_store.resolve_open_scada_incident(
                dev_id,
                resolved_through_ts=max_dt.isoformat(),
                note="实时测点已恢复稳态正常，系统自动消除报警",
            )
            for res_item in auto_resolved:
                transitions.append((res_item, "AUTO_RESOLVED"))
    return transitions


CHANNEL_METADATA: dict[str, dict[str, Any]] = {
    "temp_de": {"col": "temp_de", "label": "驱动端轴承温度", "unit": "℃", "warn_key": "temp_warn", "trip_key": "temp_trip", "dir": "high"},
    "temp_nde": {"col": "temp_nde", "label": "非驱动端轴承温度", "unit": "℃", "warn_key": "temp_warn", "trip_key": "temp_trip", "dir": "high"},
    "vib_de": {"col": "vib_rms_de", "label": "驱动端振动 RMS", "unit": "mm/s", "warn_key": "vib_warn", "trip_key": "vib_trip", "dir": "high"},
    "vib_nde": {"col": "vib_rms_nde", "label": "非驱动端振动 RMS", "unit": "mm/s", "warn_key": "vib_warn", "trip_key": "vib_trip", "dir": "high"},
    "press_in": {"col": "press_in", "label": "泵入口吸入压力", "unit": "MPa", "warn_key": "press_in_warn", "trip_key": "press_in_trip", "dir": "low"},
    "press_out": {"col": "press_out", "label": "泵出口排出压力", "unit": "MPa", "warn_key": None, "trip_key": None, "dir": "high"},
    "flow": {"col": "flow_rate", "label": "输送流量", "unit": "m³/h", "warn_key": "flow_warn", "trip_key": None, "dir": "low"},
    "current": {"col": "motor_current", "label": "电机三相电流", "unit": "A", "warn_key": "current_high", "trip_key": None, "dir": "high"},
}


def compute_channel_window_metrics(
    device_id: str,
    channel: str,
    start_time: str = "",
    end_time: str = "",
    *,
    threshold_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """计算单通道数据图在指定时间范围 [start_time, end_time] 内的完整统计与越限指标。"""
    ch_key = (channel or "").strip()
    meta = CHANNEL_METADATA.get(ch_key)
    if meta is None:
        raise ValueError(f"不支持的数据通道：{channel}")

    th_map = effective_thresholds(threshold_overrides)
    warn_th = th_map[meta["warn_key"]] if meta["warn_key"] else None
    trip_th = th_map[meta["trip_key"]] if meta["trip_key"] else None

    devices = list_scada_devices(csv_fallback="")
    dev_meta = next((d for d in devices if d["device_id"] == device_id), None)
    now_anchor = datetime.fromisoformat(dev_meta["max_time"]) if dev_meta else datetime.now()
    s_dt = (
        parse_smart_bound(start_time, now_anchor, prefer_past=False)
        if start_time.strip()
        else (now_anchor - timedelta(minutes=30))
    )
    e_dt = parse_smart_bound(end_time, now_anchor, prefer_past=False) if end_time.strip() else now_anchor
    if e_dt < s_dt:
        raise ValueError("结束时刻不能早于起始时刻")

    records = query_scada_telemetry(device_id, s_dt.isoformat(), e_dt.isoformat(), csv_path="")
    base_res = {
        "device_id": device_id,
        "channel": ch_key,
        "label": meta["label"],
        "unit": meta["unit"],
        "start_time": s_dt.isoformat(),
        "end_time": e_dt.isoformat(),
        "sample_count": len(records),
        "warn_threshold": warn_th,
        "trip_threshold": trip_th,
    }
    if not records:
        return {
            **base_res,
            "latest": None,
            "latest_ts": "",
            "min": None,
            "min_ts": "",
            "max": None,
            "max_ts": "",
            "mean": None,
            "median": None,
            "std": None,
            "range": None,
            "cv_pct": None,
            "slope_per_min": None,
            "trend": "该时间范围内无数据",
            "breach_warn_count": 0,
            "breach_trip_count": 0,
            "breach_ratio_pct": 0.0,
        }

    col = meta["col"]
    df = pd.DataFrame(records)
    vals = df[col].astype(float)
    tss = df["timestamp"].astype(str).tolist()
    min_idx = int(vals.idxmin())
    max_idx = int(vals.idxmax())
    mean_v = float(vals.mean())
    median_v = float(vals.median())
    std_v = float(vals.std(ddof=0)) if len(vals) > 1 else 0.0
    min_v = float(vals.iloc[min_idx])
    max_v = float(vals.iloc[max_idx])
    latest_v = float(vals.iloc[-1])
    cv_pct = round((std_v / abs(mean_v)) * 100.0, 2) if abs(mean_v) > 1e-9 else 0.0

    # 线性回归斜率（单位 / 分钟）
    ts_sec = (pd.to_datetime(df["timestamp"]) - pd.to_datetime(df["timestamp"]).iloc[0]).dt.total_seconds().to_numpy()
    slope_per_min = 0.0
    if len(ts_sec) >= 2 and float(ts_sec[-1] - ts_sec[0]) > 0.0:
        x_min = ts_sec / 60.0
        x_mean = float(x_min.mean())
        y_arr = vals.to_numpy()
        denom = float(((x_min - x_mean) ** 2).sum())
        if denom > 1e-9:
            slope_per_min = float(((x_min - x_mean) * (y_arr - mean_v)).sum() / denom)

    breach_warn = 0
    breach_trip = 0
    if meta["dir"] == "high":
        if warn_th is not None:
            breach_warn = int((vals >= warn_th).sum())
        if trip_th is not None:
            breach_trip = int((vals >= trip_th).sum())
    else:
        if warn_th is not None:
            breach_warn = int((vals <= warn_th).sum())
        if trip_th is not None:
            breach_trip = int((vals <= trip_th).sum())

    if abs(slope_per_min) < 1e-4:
        trend = "平稳"
    elif slope_per_min > 0:
        trend = f"上升 (+{slope_per_min:.3f} {meta['unit']}/min)"
    else:
        trend = f"下降 ({slope_per_min:.3f} {meta['unit']}/min)"

    decimals = 3 if ch_key in ("press_in", "press_out") else (1 if ch_key.startswith("temp") else 2)
    return {
        **base_res,
        "latest": round(latest_v, decimals),
        "latest_ts": tss[-1],
        "min": round(min_v, decimals),
        "min_ts": tss[min_idx],
        "max": round(max_v, decimals),
        "max_ts": tss[max_idx],
        "mean": round(mean_v, decimals),
        "median": round(median_v, decimals),
        "std": round(std_v, decimals),
        "range": round(max_v - min_v, decimals),
        "cv_pct": cv_pct,
        "slope_per_min": round(slope_per_min, 4),
        "trend": trend,
        "breach_warn_count": breach_warn,
        "breach_trip_count": breach_trip,
        "breach_ratio_pct": round((breach_warn / len(vals)) * 100.0, 1),
    }


def enrich_incidents_with_live_state(
    items: list[dict[str, Any]],
    devices: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """为每条报警附加对应设备运行模式、最新实时测点状态与是否已恢复正常的指示。"""
    dev_map = {d["device_id"]: d for d in devices}
    enriched: list[dict[str, Any]] = []
    for item in items:
        dev = dev_map.get(item["device_id"])
        live_state = dev["latest_state"] if dev else "NO_DATA"
        live_alarm = dev["latest_alarm"] if dev else "NONE"
        live_max_ts = dev["max_time"] if dev else ""
        op_mode = dev.get("operational_mode", "ACTIVE") if dev else "ACTIVE"
        recovered = bool(
            item["status"] != "RESOLVED"
            and dev is not None
            and dev.get("point_count", 0) > 0
            and live_state == "NORMAL"
            and live_alarm == "NONE"
        )
        enriched.append(
            {
                **item,
                "device_display_name": (dev.get("display_name") if dev else "") or item["device_id"],
                "device_location": (dev.get("location") if dev else "") or "",
                "device_operational_mode": op_mode,
                "live_operating_state": live_state,
                "live_latest_time": live_max_ts,
                "telemetry_recovered": recovered,
            }
        )
    return enriched


def scan_scada_active_alerts(*, csv_fallback: str = "") -> list[dict[str, Any]]:
    """无状态扫描 SCADA 实时库最新 30 分钟并返回当前命中记录。"""
    alerts: list[dict[str, Any]] = []
    devices = list_scada_devices(csv_fallback=csv_fallback)
    for dev in devices:
        dev_id = dev["device_id"]
        min_dt = datetime.fromisoformat(dev["min_time"])
        max_dt = datetime.fromisoformat(dev["max_time"])
        win_start = max(min_dt, max_dt - timedelta(minutes=30)).isoformat()
        win_end = max_dt.isoformat()
        use_csv = csv_fallback if dev["source"] == "csv" else ""
        records = query_scada_telemetry(dev_id, win_start, win_end, csv_path=use_csv)
        detected = _evaluate_records_alert(dev_id, records)
        if detected is None:
            continue
        alerts.append(
            {
                "incident_id": f"scada:{dev_id}",
                "device_id": dev_id,
                "source": "SCADA_MONITOR",
                "severity": detected["severity"],
                "code": detected["code"],
                "title": detected["title"],
                "detail": detected["detail"],
                "reporter": "SCADA 规则实时扫描",
                "status": "OPEN",
                "external_ref": "",
                "created_at": detected["window_start"],
                "updated_at": detected["window_end"],
                "resolved_at": "",
                "work_order_id": "",
                "window_start": detected["window_start"],
                "window_end": detected["window_end"],
                "peak_snapshot": detected["peak_snapshot"],
                "lookback_minutes": 30,
                "is_live": True,
            }
        )
    return alerts


def format_incidents_csv(items: list[dict[str, Any]]) -> str:
    """将故障与预警列表导出为带 UTF-8 BOM 的 CSV 文本。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "incident_id",
            "device_id",
            "severity",
            "source",
            "code",
            "title",
            "detail",
            "reporter",
            "status",
            "work_order_id",
            "ack_by",
            "ack_at",
            "resolved_at",
            "resolution_note",
            "created_at",
            "updated_at",
        ]
    )
    for item in items:
        writer.writerow(
            [
                item.get("incident_id", ""),
                item.get("device_id", ""),
                item.get("severity", ""),
                item.get("source", ""),
                item.get("code", ""),
                item.get("title", ""),
                item.get("detail", ""),
                item.get("reporter", ""),
                item.get("status", ""),
                item.get("work_order_id", ""),
                item.get("ack_by", ""),
                item.get("ack_at", ""),
                item.get("resolved_at", ""),
                item.get("resolution_note", ""),
                item.get("created_at", ""),
                item.get("updated_at", ""),
            ]
        )
    return "\ufeff" + buf.getvalue()


def format_series_csv(device_id: str, series: list[dict[str, Any]]) -> str:
    """将设备 SCADA 时序导出为带 UTF-8 BOM 的 CSV 文本。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "device_id",
            "timestamp",
            "flow_rate",
            "press_out",
            "press_in",
            "temp_de",
            "temp_nde",
            "vib_rms_de",
            "vib_rms_nde",
            "motor_current",
            "operating_state",
        ]
    )
    for pt in series:
        writer.writerow(
            [
                device_id,
                pt.get("ts", ""),
                pt.get("flow", ""),
                pt.get("press_out", ""),
                pt.get("press_in", ""),
                pt.get("temp_de", ""),
                pt.get("temp_nde", ""),
                pt.get("vib_de", ""),
                pt.get("vib_nde", ""),
                pt.get("current", ""),
                pt.get("state", ""),
            ]
        )
    return "\ufeff" + buf.getvalue()


__all__ = [
    "CHANNEL_METADATA",
    "INCIDENT_SEVERITIES",
    "INCIDENT_SOURCES",
    "INCIDENT_STATUSES",
    "IncidentStore",
    "_thresholds_dict",
    "classify_error_category",
    "compute_channel_window_metrics",
    "effective_thresholds",
    "enrich_incidents_with_live_state",
    "evaluate_and_latch_scada_incidents",
    "format_incidents_csv",
    "format_series_csv",
    "list_scada_devices",
    "parse_smart_bound",
    "query_device_scada_series",
    "query_scada_frames_after",
    "resolve_end_and_lookback",
    "resolve_series_window",
    "scan_scada_active_alerts",
]
