"""生产级外部设备数据库增量连接与同步引擎。

外部数据库极简契约：
- 支持任意 SQLAlchemy 标准连接 URL（如 ``sqlite:///...``、``postgresql://...``、``mysql+pymysql://...``）
  或直接填入本地/网络共享盘 SQLite 文件路径。
- 上游表仅需包含 ``timestamp`` 与 8 列基础传感器浮点值：
  ``flow_rate, press_out, press_in, temp_de, temp_nde, vib_rms_de, vib_rms_nde, motor_current``。
- 若上游表含 ``device_id`` 列则按设备位号过滤；若为单泵专表无 ``device_id`` 列则自动归属至当前台账设备。
- ``operating_state`` 与 ``alarm_code`` 列完全可选，缺失时由生产入库引擎按国标阈值自动推导。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
import re
from threading import Event, RLock, Thread
import time as time_mod
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from src.core.logger import get_logger
from src.frontend.ops_store import AuditStore, DeviceRegistryStore
from src.frontend.telemetry_store import ingest_scada_frames, parse_flexible_timestamp
from src.utils.config_loader import PROJECT_PATH

logger = get_logger(__name__)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
REQUIRED_SENSOR_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "flow_rate",
    "press_out",
    "press_in",
    "temp_de",
    "temp_nde",
    "vib_rms_de",
    "vib_rms_nde",
    "motor_current",
)
INITIAL_SYNC_LOOKBACK_HOURS = 12
SYNC_BATCH_LIMIT = 1500


def validate_table_identifier(table_name: str) -> str:
    cleaned = (table_name or "").strip() or "scada_telemetry"
    if not _IDENTIFIER_RE.match(cleaned):
        raise ValueError(f"非法的上游数据表名：{table_name}")
    return cleaned


def normalize_db_url(raw_url: str) -> str:
    """将本地 SQLite 文件路径或标准 SQLAlchemy URL 规范化为可连接 URL。"""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        raise ValueError("数据库连接地址不能为空")
    if "://" in cleaned:
        if cleaned.startswith("sqlite:///") and not cleaned.startswith("sqlite:///:memory:"):
            raw_path = cleaned[len("sqlite:///") :]
            p = Path(raw_path)
            if not p.is_absolute():
                p = (PROJECT_PATH / p).resolve()
            return f"sqlite:///{p.as_posix()}"
        return cleaned

    p = Path(cleaned)
    if not p.is_absolute():
        p = (PROJECT_PATH / p).resolve()
    if not p.is_file():
        raise ValueError(f"未找到指定的 SQLite 设备数据库文件：{p}")
    return f"sqlite:///{p.as_posix()}"


def _open_upstream_engine(norm_url: str) -> Engine:
    is_sqlite = norm_url.startswith("sqlite:")
    connect_args = {"check_same_thread": False, "timeout": 10} if is_sqlite else {}
    return create_engine(norm_url, connect_args=connect_args, pool_pre_ping=True)


def _resolve_target_table(eng: Engine, requested_table: str) -> tuple[str, set[str]]:
    tbl = validate_table_identifier(requested_table)
    insp = inspect(eng)
    table_names = set(insp.get_table_names())
    if tbl not in table_names:
        # 兼容常见备选表名 scada_source_telemetry
        if tbl == "scada_telemetry" and "scada_source_telemetry" in table_names:
            tbl = "scada_source_telemetry"
        else:
            avail = ", ".join(sorted(table_names)[:6]) or "空库无表"
            raise ValueError(f"上游数据库中不存在表 '{tbl}'（当前可见表：{avail}）")

    col_names = {str(col["name"]) for col in insp.get_columns(tbl)}
    missing = [c for c in REQUIRED_SENSOR_COLUMNS if c not in col_names]
    if missing:
        raise ValueError(f"上游表 '{tbl}' 缺少必要传感器列：{', '.join(missing)}")
    return tbl, col_names


def probe_upstream_database(
    raw_url: str,
    *,
    table_name: str = "scada_telemetry",
    device_id: str = "",
) -> dict[str, Any]:
    """测试外部设备数据库连接、校验表结构并返回总行数与时间边界。"""
    norm_url = normalize_db_url(raw_url)
    eng = _open_upstream_engine(norm_url)
    try:
        tbl, col_names = _resolve_target_table(eng, table_name)
        has_dev_col = "device_id" in col_names
        dev = (device_id or "").strip()
        with eng.connect() as conn:
            if has_dev_col and dev:
                row = conn.execute(
                    text(f"SELECT COUNT(*), MIN(timestamp), MAX(timestamp) FROM {tbl} WHERE device_id = :dev"),
                    {"dev": dev},
                ).fetchone()
            else:
                row = conn.execute(
                    text(f"SELECT COUNT(*), MIN(timestamp), MAX(timestamp) FROM {tbl}")
                ).fetchone()
            distinct_devs: list[str] = []
            if has_dev_col:
                distinct_devs = [
                    str(r[0])
                    for r in conn.execute(
                        text(f"SELECT DISTINCT device_id FROM {tbl} ORDER BY device_id ASC LIMIT 20")
                    ).fetchall()
                    if r[0] is not None
                ]
        total_rows = int(row[0] or 0) if row else 0
        min_ts = parse_flexible_timestamp(str(row[1])).isoformat() if row and row[1] else ""
        max_ts = parse_flexible_timestamp(str(row[2])).isoformat() if row and row[2] else ""
        return {
            "ok": True,
            "normalized_url": norm_url,
            "resolved_table": tbl,
            "has_device_id_column": has_dev_col,
            "devices": distinct_devs,
            "matching_rows": total_rows,
            "min_time": min_ts,
            "max_time": max_ts,
        }
    finally:
        eng.dispose()


def sync_device_from_upstream(
    dev_reg: dict[str, Any],
    *,
    batch_limit: int = SYNC_BATCH_LIMIT,
    max_batches: int = 8,
) -> dict[str, Any]:
    """从设备台账登记的外部数据库增量拉取新帧并写入生产实时表 ``scada_telemetry``。"""
    dev_id = str(dev_reg.get("device_id") or "").strip()
    raw_url = str(dev_reg.get("source_db_url") or "").strip()
    req_tbl = str(dev_reg.get("source_table") or "scada_telemetry").strip()
    cursor_ts = str(dev_reg.get("sync_cursor_ts") or "").strip()
    if not dev_id or not raw_url:
        raise ValueError("设备未配置上游数据库连接地址")

    norm_url = normalize_db_url(raw_url)
    eng = _open_upstream_engine(norm_url)
    try:
        tbl, col_names = _resolve_target_table(eng, req_tbl)
        has_dev_col = "device_id" in col_names
        has_state_col = "operating_state" in col_names
        has_alarm_col = "alarm_code" in col_names

        select_cols = list(REQUIRED_SENSOR_COLUMNS)
        if has_state_col:
            select_cols.append("operating_state")
        if has_alarm_col:
            select_cols.append("alarm_code")
        col_sql = ", ".join(select_cols)

        with eng.connect() as conn:
            # 检测上游库是否被重置到早于游标的时段；若是或首次无游标，默认同步最新 12 小时基线
            if has_dev_col:
                max_row = conn.execute(
                    text(f"SELECT MAX(timestamp) FROM {tbl} WHERE device_id = :dev"),
                    {"dev": dev_id},
                ).fetchone()
            else:
                max_row = conn.execute(text(f"SELECT MAX(timestamp) FROM {tbl}")).fetchone()

            raw_max = str(max_row[0] or "").strip() if max_row and max_row[0] is not None else ""
            if not raw_max:
                return {
                    "device_id": dev_id,
                    "synced_frames": 0,
                    "inserted": 0,
                    "updated": 0,
                    "cursor_ts": cursor_ts,
                    "resolved_table": tbl,
                }

            upstream_max_dt = parse_flexible_timestamp(raw_max)
            upstream_max_iso = upstream_max_dt.isoformat()

            effective_cursor = cursor_ts
            inclusive_start = False
            if effective_cursor:
                try:
                    cur_dt = parse_flexible_timestamp(effective_cursor)
                    if upstream_max_dt < cur_dt:
                        # 上游库时间线回退（如切换了演练库），重新按最新 12 小时拉取
                        effective_cursor = ""
                except ValueError:
                    effective_cursor = ""

            if not effective_cursor:
                lookback_start = upstream_max_dt - timedelta(hours=INITIAL_SYNC_LOOKBACK_HOURS)
                effective_cursor = lookback_start.isoformat()
                inclusive_start = True

            total_synced = 0
            total_inserted = 0
            total_updated = 0
            latest_cursor = cursor_ts

            for _ in range(max(1, int(max_batches))):
                op = ">=" if inclusive_start else ">"
                params: dict[str, Any] = {
                    "cursor_iso": effective_cursor,
                    "cursor_space": effective_cursor.replace("T", " "),
                    "lim": max(1, int(batch_limit)),
                }
                # 兼容上游 timestamp 采用 'YYYY-MM-DDTHH:MM:SS' 或 'YYYY-MM-DD HH:MM:SS' 存储
                ts_expr = "REPLACE(CAST(timestamp AS TEXT), ' ', 'T')"
                if has_dev_col:
                    params["dev"] = dev_id
                    sql = text(
                        f"SELECT {col_sql} FROM {tbl} "
                        f"WHERE device_id = :dev AND {ts_expr} {op} :cursor_iso "
                        f"ORDER BY {ts_expr} ASC LIMIT :lim"
                    )
                else:
                    sql = text(
                        f"SELECT {col_sql} FROM {tbl} "
                        f"WHERE {ts_expr} {op} :cursor_iso "
                        f"ORDER BY {ts_expr} ASC LIMIT :lim"
                    )

                rows = conn.execute(sql, params).mappings().all()
                if not rows:
                    break

                frames: list[dict[str, Any]] = []
                for r in rows:
                    ts_iso = parse_flexible_timestamp(str(r["timestamp"])).isoformat()
                    frame: dict[str, Any] = {
                        "device_id": dev_id,
                        "timestamp": ts_iso,
                        "flow_rate": float(r["flow_rate"]),
                        "press_out": float(r["press_out"]),
                        "press_in": float(r["press_in"]),
                        "temp_de": float(r["temp_de"]),
                        "temp_nde": float(r["temp_nde"]),
                        "vib_rms_de": float(r["vib_rms_de"]),
                        "vib_rms_nde": float(r["vib_rms_nde"]),
                        "motor_current": float(r["motor_current"]),
                        "operating_state": str(r["operating_state"] or "") if has_state_col else "",
                        "alarm_code": str(r["alarm_code"] or "") if has_alarm_col else "",
                    }
                    frames.append(frame)

                ing = ingest_scada_frames(frames)
                total_synced += int(ing["ingested"])
                total_inserted += int(ing["inserted"])
                total_updated += int(ing["updated"])
                latest_cursor = frames[-1]["timestamp"]
                effective_cursor = latest_cursor
                inclusive_start = False

                if len(rows) < batch_limit or latest_cursor >= upstream_max_iso:
                    break

            return {
                "device_id": dev_id,
                "synced_frames": total_synced,
                "inserted": total_inserted,
                "updated": total_updated,
                "cursor_ts": latest_cursor or cursor_ts,
                "resolved_table": tbl,
            }
    finally:
        eng.dispose()


class DeviceDbSyncManager:
    """生产后台数据库同步守护器：按台账配置的周期增量同步各设备数据库并触发阈值锁存。"""

    def __init__(
        self,
        *,
        device_registry: DeviceRegistryStore,
        audit_store: AuditStore,
        on_frames_synced: Callable[[str, str, int], None] | None = None,
    ) -> None:
        self.device_registry = device_registry
        self.audit_store = audit_store
        self.on_frames_synced = on_frames_synced
        self._lock = RLock()
        self._stop_event = Event()
        self._wake_event = Event()
        self._thread: Thread | None = None
        self._last_due_mono: dict[str, float] = {}

    def sync_one(self, device_id: str, *, actor: str = "db-sync") -> dict[str, Any]:
        dev = self.device_registry.get_device(device_id)
        if dev is None:
            raise LookupError(f"未找到设备台账：{device_id}")
        if not str(dev.get("source_db_url") or "").strip():
            raise ValueError(f"设备 {device_id} 尚未配置上游数据库连接地址")

        with self._lock:
            try:
                res = sync_device_from_upstream(dev)
                synced = int(res["synced_frames"])
                cursor_ts = str(res["cursor_ts"] or "")
                self.device_registry.update_sync_result(
                    device_id,
                    cursor_ts=cursor_ts,
                    status="OK",
                    error="",
                )
                if synced > 0:
                    self.device_registry.touch_ingest(device_id, cursor_ts, synced)
                    if self.on_frames_synced is not None:
                        self.on_frames_synced(device_id, cursor_ts, synced)
                    if actor != "db-sync-worker":
                        self.audit_store.record(
                            level="INFO",
                            category="INGEST",
                            actor=actor,
                            device_id=device_id,
                            action="DB_SYNC_MANUAL",
                            summary=f"从设备库同步 {synced} 帧（游标至 {cursor_ts[11:19] if len(cursor_ts) >= 19 else cursor_ts}）",
                        )
                self._last_due_mono[device_id] = time_mod.monotonic()
                return res
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                prev_status = str(dev.get("last_sync_status") or "")
                self.device_registry.update_sync_result(
                    device_id,
                    status="ERROR",
                    error=str(exc),
                )
                if prev_status != "ERROR" or actor != "db-sync-worker":
                    logger.warning("设备 %s 数据库同步失败：%s", device_id, err_msg)
                    self.audit_store.record(
                        level="ERROR",
                        category="INGEST",
                        actor=actor,
                        device_id=device_id,
                        action="DB_SYNC_ERROR",
                        summary=f"设备 {device_id} 上游数据库同步异常",
                        detail=str(exc),
                    )
                raise

    def sync_all_enabled(self, *, actor: str = "pc-console") -> dict[str, Any]:
        reg_map = self.device_registry.list_registered()
        synced_total = 0
        succeeded: list[str] = []
        failed: dict[str, str] = {}
        for dev_id, reg in reg_map.items():
            if not str(reg.get("source_db_url") or "").strip():
                continue
            try:
                res = self.sync_one(dev_id, actor=actor)
                synced_total += int(res["synced_frames"])
                succeeded.append(dev_id)
            except Exception as exc:
                failed[dev_id] = str(exc)
        return {
            "succeeded": succeeded,
            "failed": failed,
            "synced_frames": synced_total,
        }

    def wake(self) -> None:
        self._wake_event.set()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._wake_event.wait(1.0):
                self._wake_event.clear()
            if self._stop_event.is_set():
                break
            now_mono = time_mod.monotonic()
            try:
                reg_map = self.device_registry.list_registered()
            except Exception:
                continue
            for dev_id, reg in reg_map.items():
                if self._stop_event.is_set():
                    break
                if not reg.get("sync_enabled") or not str(reg.get("source_db_url") or "").strip():
                    continue
                interval = max(2, int(reg.get("sync_interval_sec") or 5))
                last_run = self._last_due_mono.get(dev_id, 0.0)
                if now_mono - last_run < interval:
                    continue
                self._last_due_mono[dev_id] = now_mono
                try:
                    self.sync_one(dev_id, actor="db-sync-worker")
                except Exception:
                    continue

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._thread = Thread(target=self._run_loop, name="phm-device-db-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


__all__ = [
    "DeviceDbSyncManager",
    "INITIAL_SYNC_LOOKBACK_HOURS",
    "REQUIRED_SENSOR_COLUMNS",
    "normalize_db_url",
    "probe_upstream_database",
    "sync_device_from_upstream",
    "validate_table_identifier",
]
