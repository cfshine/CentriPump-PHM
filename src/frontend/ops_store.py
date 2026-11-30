"""生产运维持久化仓库：审计日志、设备台账（含运行模式/独立阈值/数据库连接）、工单全生命周期与鲜活度判定。"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any

MAX_AUDIT_ROWS = 20_000
DEVICE_OPERATIONAL_MODES = frozenset({"ACTIVE", "MAINTENANCE", "STANDBY"})
WORK_ORDER_TYPES = frozenset({"CORRECTIVE", "PREVENTIVE", "INSPECTION"})
WORK_ORDER_STATUSES = frozenset({"IN_PROGRESS", "COMPLETED"})
ALLOWED_THRESHOLD_KEYS = frozenset(
    {
        "temp_warn",
        "temp_trip",
        "vib_warn",
        "vib_trip",
        "press_in_warn",
        "press_in_trip",
        "flow_warn",
        "current_high",
        "current_low",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sanitize_threshold_overrides(raw: dict[str, Any] | None) -> dict[str, float]:
    if not raw:
        return {}
    cleaned: dict[str, float] = {}
    for k, v in raw.items():
        if k not in ALLOWED_THRESHOLD_KEYS or v is None or v == "":
            continue
        val = float(v)
        cleaned[k] = round(val, 4)
    return cleaned


class AuditStore:
    """持久化记录系统关键操作、认证、数据入库、库同步、工单生命周期、报警处置与诊断异常。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    category TEXT NOT NULL,
                    actor TEXT NOT NULL DEFAULT 'system',
                    device_id TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs (timestamp DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_cat_lvl ON audit_logs (category, level)")
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "timestamp": row["timestamp"],
            "level": row["level"],
            "category": row["category"],
            "actor": row["actor"],
            "device_id": row["device_id"],
            "action": row["action"],
            "summary": row["summary"],
            "detail": row["detail"],
        }

    def record(
        self,
        *,
        level: str = "INFO",
        category: str = "SYSTEM",
        actor: str = "system",
        device_id: str = "",
        action: str = "",
        summary: str = "",
        detail: str = "",
    ) -> dict[str, Any]:
        ts = _utc_now_iso()
        lvl = (level or "INFO").strip().upper()
        cat = (category or "SYSTEM").strip().upper()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_logs (
                    timestamp, level, category, actor, device_id, action, summary, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    lvl,
                    cat,
                    (actor or "system").strip(),
                    (device_id or "").strip(),
                    (action or "").strip(),
                    (summary or "").strip(),
                    (detail or "").strip(),
                ),
            )
            row_id = int(cur.lastrowid or 0)
            total = int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] or 0)
            if total > MAX_AUDIT_ROWS:
                excess = total - MAX_AUDIT_ROWS
                conn.execute(
                    "DELETE FROM audit_logs WHERE id IN (SELECT id FROM audit_logs ORDER BY id ASC LIMIT ?)",
                    (excess,),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM audit_logs WHERE id = ?", (row_id,)).fetchone()
            return self._row_to_dict(row)

    def query(
        self,
        *,
        category: str = "",
        level: str = "",
        q: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        cat = (category or "").strip().upper()
        lvl = (level or "").strip().upper()
        kw = (q or "").strip().lower()
        if cat and cat != "ALL":
            clauses.append("category = ?")
            params.append(cat)
        if lvl and lvl != "ALL":
            clauses.append("level = ?")
            params.append(lvl)
        if kw:
            clauses.append(
                "(LOWER(actor) LIKE ? OR LOWER(device_id) LIKE ? OR LOWER(action) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(detail) LIKE ?)"
            )
            like = f"%{kw}%"
            params.extend([like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(500, int(limit)))
        params.append(lim)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM audit_logs {where_sql} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]


def format_audit_logs_csv(items: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "timestamp", "level", "category", "actor", "device_id", "action", "summary", "detail"])
    for r in items:
        writer.writerow(
            [
                r.get("id", ""),
                r.get("timestamp", ""),
                r.get("level", ""),
                r.get("category", ""),
                r.get("actor", ""),
                r.get("device_id", ""),
                r.get("action", ""),
                r.get("summary", ""),
                r.get("detail", ""),
            ]
        )
    return "\ufeff" + buf.getvalue()


def tail_app_log(log_file: Path, *, lines: int = 120) -> list[str]:
    """安全读取滚动日志文件末尾 N 行，文件不存在时返回空列表。"""
    path = Path(log_file)
    if not path.is_file():
        return []
    count = max(1, min(1000, int(lines)))
    text = path.read_text(encoding="utf-8", errors="replace")
    all_lines = text.splitlines()
    return all_lines[-count:]


class DeviceRegistryStore:
    """离心泵资产记录表、运行模式（正常/检修抑制/备用）、单机阈值与上游数据库连接仓库。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS device_registry (
                    device_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    rated_flow REAL,
                    rated_head REAL,
                    notes TEXT NOT NULL DEFAULT '',
                    operational_mode TEXT NOT NULL DEFAULT 'ACTIVE',
                    threshold_overrides_json TEXT NOT NULL DEFAULT '',
                    last_ingested_at TEXT NOT NULL DEFAULT '',
                    last_frame_ts TEXT NOT NULL DEFAULT '',
                    ingested_frames INTEGER NOT NULL DEFAULT 0,
                    source_db_url TEXT NOT NULL DEFAULT '',
                    source_table TEXT NOT NULL DEFAULT 'scada_telemetry',
                    sync_enabled INTEGER NOT NULL DEFAULT 0,
                    sync_interval_sec INTEGER NOT NULL DEFAULT 5,
                    sync_cursor_ts TEXT NOT NULL DEFAULT '',
                    last_sync_at TEXT NOT NULL DEFAULT '',
                    last_sync_status TEXT NOT NULL DEFAULT 'IDLE',
                    last_sync_error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cols = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(device_registry)").fetchall()
            }
            migrations = [
                ("operational_mode", "TEXT NOT NULL DEFAULT 'ACTIVE'"),
                ("threshold_overrides_json", "TEXT NOT NULL DEFAULT ''"),
                ("source_db_url", "TEXT NOT NULL DEFAULT ''"),
                ("source_table", "TEXT NOT NULL DEFAULT 'scada_telemetry'"),
                ("sync_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("sync_interval_sec", "INTEGER NOT NULL DEFAULT 5"),
                ("sync_cursor_ts", "TEXT NOT NULL DEFAULT ''"),
                ("last_sync_at", "TEXT NOT NULL DEFAULT ''"),
                ("last_sync_status", "TEXT NOT NULL DEFAULT 'IDLE'"),
                ("last_sync_error", "TEXT NOT NULL DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE device_registry ADD COLUMN {col_name} {col_def}")
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        raw_th = str(row["threshold_overrides_json"] or "").strip() if "threshold_overrides_json" in keys else ""
        th_overrides: dict[str, float] = {}
        if raw_th:
            try:
                th_overrides = sanitize_threshold_overrides(json.loads(raw_th))
            except (json.JSONDecodeError, TypeError, ValueError):
                th_overrides = {}
        op_mode = (str(row["operational_mode"] or "ACTIVE").strip().upper() if "operational_mode" in keys else "ACTIVE")
        if op_mode not in DEVICE_OPERATIONAL_MODES:
            op_mode = "ACTIVE"
        return {
            "device_id": row["device_id"],
            "display_name": row["display_name"],
            "location": row["location"],
            "rated_flow": row["rated_flow"],
            "rated_head": row["rated_head"],
            "notes": row["notes"],
            "operational_mode": op_mode,
            "threshold_overrides": th_overrides,
            "last_ingested_at": row["last_ingested_at"],
            "last_frame_ts": row["last_frame_ts"],
            "ingested_frames": int(row["ingested_frames"] or 0),
            "source_db_url": row["source_db_url"] if "source_db_url" in keys else "",
            "source_table": (row["source_table"] if "source_table" in keys else "") or "scada_telemetry",
            "sync_enabled": bool(int(row["sync_enabled"] or 0)) if "sync_enabled" in keys else False,
            "sync_interval_sec": int(row["sync_interval_sec"] or 5) if "sync_interval_sec" in keys else 5,
            "sync_cursor_ts": row["sync_cursor_ts"] if "sync_cursor_ts" in keys else "",
            "last_sync_at": row["last_sync_at"] if "last_sync_at" in keys else "",
            "last_sync_status": (row["last_sync_status"] if "last_sync_status" in keys else "") or "IDLE",
            "last_sync_error": row["last_sync_error"] if "last_sync_error" in keys else "",
            "updated_at": row["updated_at"],
        }

    def touch_ingest(self, device_id: str, frame_ts: str, count: int) -> None:
        dev = (device_id or "").strip()
        if not dev:
            return
        now = _utc_now_iso()
        n = max(0, int(count))
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT last_frame_ts, ingested_frames FROM device_registry WHERE device_id = ?",
                (dev,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO device_registry (
                        device_id, display_name, location, notes,
                        last_ingested_at, last_frame_ts, ingested_frames, updated_at
                    ) VALUES (?, ?, '', '', ?, ?, ?, ?)
                    """,
                    (dev, dev, now, frame_ts, n, now),
                )
            else:
                prev_ts = str(existing["last_frame_ts"] or "")
                next_ts = max(prev_ts, frame_ts) if prev_ts else frame_ts
                conn.execute(
                    """
                    UPDATE device_registry
                    SET last_ingested_at = ?, last_frame_ts = ?,
                        ingested_frames = ingested_frames + ?, updated_at = ?
                    WHERE device_id = ?
                    """,
                    (now, next_ts, n, now, dev),
                )
            conn.commit()

    def set_operational_mode(self, device_id: str, mode: str) -> dict[str, Any] | None:
        dev = (device_id or "").strip()
        target_mode = (mode or "").strip().upper()
        if target_mode not in DEVICE_OPERATIONAL_MODES:
            raise ValueError(f"不支持的设备运行模式：{mode}")
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM device_registry WHERE device_id = ?", (dev,)).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO device_registry (device_id, display_name, operational_mode, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (dev, dev, target_mode, now),
                )
            else:
                conn.execute(
                    "UPDATE device_registry SET operational_mode = ?, updated_at = ? WHERE device_id = ?",
                    (target_mode, now, dev),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM device_registry WHERE device_id = ?", (dev,)).fetchone()
            return self._row_to_dict(row) if row else None

    def upsert_device(
        self,
        device_id: str,
        *,
        display_name: str = "",
        location: str = "",
        rated_flow: float | None = None,
        rated_head: float | None = None,
        notes: str = "",
        operational_mode: str | None = None,
        threshold_overrides: dict[str, Any] | None = None,
        source_db_url: str | None = None,
        source_table: str | None = None,
        sync_enabled: bool | None = None,
        sync_interval_sec: int | None = None,
        reset_cursor: bool = False,
    ) -> dict[str, Any]:
        dev = (device_id or "").strip()
        if not dev:
            raise ValueError("设备位号不能为空")
        now = _utc_now_iso()
        d_name = (display_name or "").strip() or dev
        loc = (location or "").strip()
        nts = (notes or "").strip()
        if operational_mode is not None and operational_mode.strip().upper() not in DEVICE_OPERATIONAL_MODES:
            raise ValueError(f"不支持的设备运行模式：{operational_mode}")

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM device_registry WHERE device_id = ?",
                (dev,),
            ).fetchone()
            if existing is None:
                eff_mode = (operational_mode or "ACTIVE").strip().upper()
                eff_th_json = (
                    json.dumps(sanitize_threshold_overrides(threshold_overrides), ensure_ascii=False)
                    if threshold_overrides
                    else ""
                )
                eff_url = (source_db_url or "").strip()
                eff_tbl = (source_table or "").strip() or "scada_telemetry"
                eff_sync = 1 if (sync_enabled if sync_enabled is not None else bool(eff_url)) else 0
                eff_interval = max(2, min(3600, int(sync_interval_sec if sync_interval_sec is not None else 5)))
                conn.execute(
                    """
                    INSERT INTO device_registry (
                        device_id, display_name, location, rated_flow, rated_head, notes,
                        operational_mode, threshold_overrides_json,
                        source_db_url, source_table, sync_enabled, sync_interval_sec, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dev,
                        d_name,
                        loc,
                        rated_flow,
                        rated_head,
                        nts,
                        eff_mode,
                        eff_th_json,
                        eff_url,
                        eff_tbl,
                        eff_sync,
                        eff_interval,
                        now,
                    ),
                )
            else:
                prev = self._row_to_dict(existing)
                eff_mode = prev["operational_mode"] if operational_mode is None else operational_mode.strip().upper()
                if threshold_overrides is None:
                    eff_th_json = (
                        json.dumps(prev["threshold_overrides"], ensure_ascii=False)
                        if prev["threshold_overrides"]
                        else ""
                    )
                else:
                    cleaned_th = sanitize_threshold_overrides(threshold_overrides)
                    eff_th_json = json.dumps(cleaned_th, ensure_ascii=False) if cleaned_th else ""
                eff_url = prev["source_db_url"] if source_db_url is None else source_db_url.strip()
                eff_tbl = prev["source_table"] if source_table is None else (source_table.strip() or "scada_telemetry")
                eff_sync = (
                    int(prev["sync_enabled"])
                    if sync_enabled is None
                    else (1 if sync_enabled and bool(eff_url) else 0)
                )
                if not eff_url:
                    eff_sync = 0
                eff_interval = (
                    prev["sync_interval_sec"]
                    if sync_interval_sec is None
                    else max(2, min(3600, int(sync_interval_sec)))
                )
                source_changed = (eff_url != prev["source_db_url"]) or (eff_tbl != prev["source_table"])
                next_cursor = "" if (reset_cursor or source_changed) else prev["sync_cursor_ts"]
                next_status = "IDLE" if (reset_cursor or source_changed) else prev["last_sync_status"]
                next_err = "" if (reset_cursor or source_changed) else prev["last_sync_error"]
                conn.execute(
                    """
                    UPDATE device_registry
                    SET display_name = ?, location = ?, rated_flow = ?, rated_head = ?, notes = ?,
                        operational_mode = ?, threshold_overrides_json = ?,
                        source_db_url = ?, source_table = ?, sync_enabled = ?, sync_interval_sec = ?,
                        sync_cursor_ts = ?, last_sync_status = ?, last_sync_error = ?, updated_at = ?
                    WHERE device_id = ?
                    """,
                    (
                        d_name,
                        loc,
                        rated_flow,
                        rated_head,
                        nts,
                        eff_mode,
                        eff_th_json,
                        eff_url,
                        eff_tbl,
                        eff_sync,
                        eff_interval,
                        next_cursor,
                        next_status,
                        next_err,
                        now,
                        dev,
                    ),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM device_registry WHERE device_id = ?", (dev,)).fetchone()
            return self._row_to_dict(row)

    def update_sync_result(
        self,
        device_id: str,
        *,
        cursor_ts: str | None = None,
        status: str = "OK",
        error: str = "",
    ) -> dict[str, Any] | None:
        dev = (device_id or "").strip()
        if not dev:
            return None
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM device_registry WHERE device_id = ?",
                (dev,),
            ).fetchone()
            if existing is None:
                return None
            next_cursor = str(existing["sync_cursor_ts"] or "") if cursor_ts is None else cursor_ts.strip()
            conn.execute(
                """
                UPDATE device_registry
                SET sync_cursor_ts = ?, last_sync_at = ?, last_sync_status = ?,
                    last_sync_error = ?, updated_at = ?
                WHERE device_id = ?
                """,
                (next_cursor, now, status.strip().upper(), error.strip()[:500], now, dev),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM device_registry WHERE device_id = ?", (dev,)).fetchone()
            return self._row_to_dict(row)

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        dev = (device_id or "").strip()
        if not dev:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM device_registry WHERE device_id = ?", (dev,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_registered(self) -> dict[str, dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM device_registry ORDER BY device_id ASC").fetchall()
        return {r["device_id"]: self._row_to_dict(r) for r in rows}

    def delete_device(self, device_id: str) -> bool:
        dev = (device_id or "").strip()
        if not dev:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM device_registry WHERE device_id = ?", (dev,))
            conn.commit()
            return int(cur.rowcount or 0) > 0


class WorkOrderStore:
    """现场维护与点检工单全生命周期仓库（支持 检修进行中 -> 已完工留档 -> 消警核销）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS work_orders (
                    work_order_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    work_type TEXT NOT NULL DEFAULT 'CORRECTIVE',
                    status TEXT NOT NULL DEFAULT 'COMPLETED',
                    incident_id TEXT NOT NULL DEFAULT '',
                    archive_trace_id TEXT NOT NULL DEFAULT '',
                    fault_summary TEXT NOT NULL,
                    actions_taken TEXT NOT NULL DEFAULT '',
                    parts_used TEXT NOT NULL DEFAULT '',
                    engineer TEXT NOT NULL,
                    post_snapshot_json TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT '',
                    completed_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(work_orders)").fetchall()}
            for col_name, col_def in [
                ("work_type", "TEXT NOT NULL DEFAULT 'CORRECTIVE'"),
                ("status", "TEXT NOT NULL DEFAULT 'COMPLETED'"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
                ("completed_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE work_orders ADD COLUMN {col_name} {col_def}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wo_dev_ts ON work_orders (device_id, created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wo_created ON work_orders (created_at DESC)")
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        raw_snap = str(row["post_snapshot_json"] or "").strip()
        snap: dict[str, Any] | None = None
        if raw_snap:
            try:
                snap = json.loads(raw_snap)
            except json.JSONDecodeError:
                snap = None
        status = (str(row["status"] or "COMPLETED").strip().upper() if "status" in keys else "COMPLETED")
        wtype = (str(row["work_type"] or "CORRECTIVE").strip().upper() if "work_type" in keys else "CORRECTIVE")
        return {
            "work_order_id": row["work_order_id"],
            "device_id": row["device_id"],
            "work_type": wtype if wtype in WORK_ORDER_TYPES else "CORRECTIVE",
            "status": status if status in WORK_ORDER_STATUSES else "COMPLETED",
            "incident_id": row["incident_id"],
            "archive_trace_id": row["archive_trace_id"],
            "fault_summary": row["fault_summary"],
            "actions_taken": row["actions_taken"],
            "parts_used": row["parts_used"],
            "engineer": row["engineer"],
            "post_snapshot": snap,
            "created_at": row["created_at"],
            "updated_at": (row["updated_at"] if "updated_at" in keys else "") or row["created_at"],
            "completed_at": row["completed_at"] if "completed_at" in keys else "",
        }

    def _generate_next_id(self, conn: sqlite3.Connection) -> str:
        day_str = datetime.now(timezone.utc).strftime("%Y%m%d")
        prefix = f"WO-{day_str}-"
        rows = conn.execute(
            "SELECT work_order_id FROM work_orders WHERE work_order_id LIKE ?",
            (f"{prefix}%",),
        ).fetchall()
        max_seq = 0
        for r in rows:
            suffix = str(r[0])[len(prefix) :]
            if suffix.isdigit():
                max_seq = max(max_seq, int(suffix))
        return f"{prefix}{max_seq + 1:03d}"

    def create_work_order(
        self,
        *,
        device_id: str,
        fault_summary: str,
        actions_taken: str = "",
        engineer: str,
        work_type: str = "CORRECTIVE",
        status: str = "COMPLETED",
        incident_id: str = "",
        archive_trace_id: str = "",
        parts_used: str = "",
        post_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dev = (device_id or "").strip()
        fault = (fault_summary or "").strip()
        actions = (actions_taken or "").strip()
        eng = (engineer or "").strip()
        wtype = (work_type or "CORRECTIVE").strip().upper()
        st = (status or "COMPLETED").strip().upper()
        if wtype not in WORK_ORDER_TYPES:
            raise ValueError(f"不支持的工单类型：{work_type}")
        if st not in WORK_ORDER_STATUSES:
            raise ValueError(f"不支持的工单状态：{status}")
        if not dev:
            raise ValueError("设备位号不能为空")
        if not fault:
            raise ValueError("故障现象或点检内容不能为空")
        if st == "COMPLETED" and not actions:
            raise ValueError("完工留档工单必须填写现场维护与消缺措施")
        if not eng:
            raise ValueError("维护工程师姓名不能为空")

        now = _utc_now_iso()
        completed_at = now if st == "COMPLETED" else ""
        snap_json = json.dumps(post_snapshot, ensure_ascii=False) if (post_snapshot and st == "COMPLETED") else ""
        with self._lock, self._connect() as conn:
            wo_id = self._generate_next_id(conn)
            conn.execute(
                """
                INSERT INTO work_orders (
                    work_order_id, device_id, work_type, status, incident_id, archive_trace_id,
                    fault_summary, actions_taken, parts_used, engineer,
                    post_snapshot_json, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    wo_id,
                    dev,
                    wtype,
                    st,
                    (incident_id or "").strip(),
                    (archive_trace_id or "").strip(),
                    fault,
                    actions,
                    (parts_used or "").strip(),
                    eng,
                    snap_json,
                    now,
                    now,
                    completed_at,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM work_orders WHERE work_order_id = ?",
                (wo_id,),
            ).fetchone()
            return self._row_to_dict(row)

    def complete_work_order(
        self,
        work_order_id: str,
        *,
        fault_summary: str = "",
        actions_taken: str = "",
        parts_used: str = "",
        engineer: str = "",
        archive_trace_id: str = "",
        post_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        wo = (work_order_id or "").strip().upper()
        if not wo:
            return None
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM work_orders WHERE UPPER(work_order_id) = ?",
                (wo,),
            ).fetchone()
            if existing is None:
                return None
            prev = self._row_to_dict(existing)
            eff_fault = fault_summary.strip() or prev["fault_summary"]
            eff_actions = actions_taken.strip() or prev["actions_taken"]
            if not eff_actions:
                raise ValueError("完工留档必须填写现场维护与消缺措施")
            eff_parts = parts_used.strip() if parts_used.strip() else prev["parts_used"]
            eff_eng = engineer.strip() or prev["engineer"]
            eff_arc = archive_trace_id.strip() or prev["archive_trace_id"]
            snap_obj = post_snapshot if post_snapshot is not None else prev["post_snapshot"]
            snap_json = json.dumps(snap_obj, ensure_ascii=False) if snap_obj else ""

            conn.execute(
                """
                UPDATE work_orders
                SET status = 'COMPLETED', fault_summary = ?, actions_taken = ?, parts_used = ?,
                    engineer = ?, archive_trace_id = ?, post_snapshot_json = ?,
                    updated_at = ?, completed_at = ?
                WHERE work_order_id = ?
                """,
                (
                    eff_fault,
                    eff_actions,
                    eff_parts,
                    eff_eng,
                    eff_arc,
                    snap_json,
                    now,
                    now,
                    prev["work_order_id"],
                ),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM work_orders WHERE work_order_id = ?",
                (prev["work_order_id"],),
            ).fetchone()
            return self._row_to_dict(updated)

    def get_work_order(self, work_order_id: str) -> dict[str, Any] | None:
        wo = (work_order_id or "").strip().upper()
        if not wo:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM work_orders WHERE UPPER(work_order_id) = ?",
                (wo,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def bind_incident(self, work_order_id: str, incident_id: str) -> dict[str, Any] | None:
        wo = (work_order_id or "").strip().upper()
        inc = (incident_id or "").strip()
        if not wo or not inc:
            return None
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM work_orders WHERE UPPER(work_order_id) = ?",
                (wo,),
            ).fetchone()
            if existing is None:
                return None
            if not str(existing["incident_id"] or "").strip():
                conn.execute(
                    "UPDATE work_orders SET incident_id = ?, updated_at = ? WHERE work_order_id = ?",
                    (inc, _utc_now_iso(), existing["work_order_id"]),
                )
                conn.commit()
                existing = conn.execute(
                    "SELECT * FROM work_orders WHERE work_order_id = ?",
                    (existing["work_order_id"],),
                ).fetchone()
            return self._row_to_dict(existing)

    def list_work_orders(
        self,
        *,
        device_id: str = "",
        status: str = "",
        work_type: str = "",
        q: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        dev = (device_id or "").strip()
        st = (status or "").strip().upper()
        wt = (work_type or "").strip().upper()
        kw = (q or "").strip().lower()
        if dev:
            clauses.append("device_id = ?")
            params.append(dev)
        if st and st != "ALL":
            clauses.append("status = ?")
            params.append(st)
        if wt and wt != "ALL":
            clauses.append("work_type = ?")
            params.append(wt)
        if kw:
            clauses.append(
                "(LOWER(work_order_id) LIKE ? OR LOWER(device_id) LIKE ? OR LOWER(incident_id) LIKE ? "
                "OR LOWER(archive_trace_id) LIKE ? OR LOWER(fault_summary) LIKE ? "
                "OR LOWER(actions_taken) LIKE ? OR LOWER(engineer) LIKE ?)"
            )
            like = f"%{kw}%"
            params.extend([like] * 7)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(500, int(limit)))
        params.append(lim)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM work_orders {where_sql} ORDER BY created_at DESC, work_order_id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]


def format_work_orders_csv(items: list[dict[str, Any]]) -> str:
    """将维修与点检工单归档列表导出为带 UTF-8 BOM 的 CSV 文本。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "work_order_id",
            "device_id",
            "work_type",
            "status",
            "engineer",
            "incident_id",
            "archive_trace_id",
            "fault_summary",
            "actions_taken",
            "parts_used",
            "created_at",
            "completed_at",
        ]
    )
    for item in items:
        writer.writerow(
            [
                item.get("work_order_id", ""),
                item.get("device_id", ""),
                item.get("work_type", ""),
                item.get("status", ""),
                item.get("engineer", ""),
                item.get("incident_id", ""),
                item.get("archive_trace_id", ""),
                item.get("fault_summary", ""),
                item.get("actions_taken", ""),
                item.get("parts_used", ""),
                item.get("created_at", ""),
                item.get("completed_at", ""),
            ]
        )
    return "\ufeff" + buf.getvalue()


def classify_freshness(
    last_ingested_at: str,
    *,
    now_utc: datetime | None = None,
) -> tuple[str, int | None]:
    """根据最近一次真实入库挂钟时间判定设备采数鲜活度。"""
    raw = (last_ingested_at or "").strip()
    if not raw:
        return "NO_DATA", None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return "NO_DATA", None

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    age = max(0, int((now - dt).total_seconds()))
    if age < 60:
        return "ONLINE", age
    if age <= 300:
        return "DELAYED", age
    return "SILENT", age


DEFAULT_SYSTEM_SETTINGS: dict[str, str] = {
    "data_source_mode": "REAL",
    "default_window_minutes": "15",
    "sim_port_start": "8768",
    "sim_port_end": "8778",
    "sim_url": "",
    "real_db_url": "",
    "real_db_table": "scada_telemetry",
    "real_db_interval_sec": "5",
    "real_http_url": "",
    "real_http_auth_header": "Authorization",
    "real_http_auth_token": "",
    "real_http_poll_sec": "5",
    "real_http_enabled": "0",
}


class SettingsStore:
    """持久化存储控制台数据源模式、测试工具扫描范围及绑定地址。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS system_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def get_all(self) -> dict[str, str]:
        result = dict(DEFAULT_SYSTEM_SETTINGS)
        with self._lock, self._connect() as conn:
            for row in conn.execute("SELECT key, value FROM system_settings").fetchall():
                result[str(row["key"])] = str(row["value"])
        return result

    def set_many(self, mapping: dict[str, Any]) -> dict[str, str]:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            for k, v in mapping.items():
                key = str(k).strip()
                if not key:
                    continue
                conn.execute(
                    """
                    INSERT INTO system_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (key, str(v), now),
                )
            conn.commit()
        return self.get_all()


__all__ = [
    "ALLOWED_THRESHOLD_KEYS",
    "AuditStore",
    "DEFAULT_SYSTEM_SETTINGS",
    "DEVICE_OPERATIONAL_MODES",
    "DeviceRegistryStore",
    "SettingsStore",
    "WORK_ORDER_STATUSES",
    "WORK_ORDER_TYPES",
    "WorkOrderStore",
    "classify_freshness",
    "format_audit_logs_csv",
    "format_work_orders_csv",
    "sanitize_threshold_overrides",
    "tail_app_log",
]
