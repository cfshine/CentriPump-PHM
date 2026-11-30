"""平行外部现场接口模拟器（完全独立于生产运行时 ``src/frontend/``）。

设计原则：
- 仅作为外部厂区环境的平行仿真进程运行：维护自身模拟的厂区历史数据库
  （``data/sim_plant_historian.db``）并以标准 HTTP 鉴权客户端身份调用生产公开接口
  （``POST /api/scada/ingest``、``POST /api/incidents/ingest``、
  ``POST /api/incidents/{id}/resolve``）。
- 严禁导入 ``src.frontend.*``、严禁直接读写任何生产数据库或调用 ``/api/console/*``。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import random
import re
import sqlite3
import statistics
from threading import Event, RLock, Thread
from typing import Any, Literal
import urllib.error
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HISTORIAN_DB_PATH = PROJECT_ROOT / "data" / "sim_plant_historian.db"
DEFAULT_TARGET_URL = "http://127.0.0.1:8765"
DEFAULT_SEED_ANCHOR_ISO = "2026-11-24T06:00:00"

FaultMode = Literal[
    "NORMAL",
    "BEARING_DRY",
    "CAVITATION",
    "OVERLOAD",
    "SEAL_LEAK",
    "STOPPED",
]

FAULT_MODE_META: dict[str, dict[str, Any]] = {
    "NORMAL": {
        "label": "正常稳态",
        "flow_rate": 100.4,
        "press_out": 0.312,
        "press_in": 0.022,
        "temp_de": 46.0,
        "temp_nde": 43.6,
        "vib_rms_de": 1.42,
        "vib_rms_nde": 1.15,
        "motor_current": 22.1,
    },
    "BEARING_DRY": {
        "label": "轴承干磨",
        "flow_rate": 96.8,
        "press_out": 0.305,
        "press_in": 0.020,
        "temp_de": 86.2,
        "temp_nde": 47.4,
        "vib_rms_de": 5.45,
        "vib_rms_nde": 1.65,
        "motor_current": 23.8,
    },
    "CAVITATION": {
        "label": "吸入汽蚀",
        "flow_rate": 68.0,
        "press_out": 0.245,
        "press_in": -0.062,
        "temp_de": 52.0,
        "temp_nde": 46.5,
        "vib_rms_de": 3.85,
        "vib_rms_nde": 2.15,
        "motor_current": 19.2,
    },
    "OVERLOAD": {
        "label": "口环过载",
        "flow_rate": 64.0,
        "press_out": 0.295,
        "press_in": 0.015,
        "temp_de": 68.5,
        "temp_nde": 49.0,
        "vib_rms_de": 3.20,
        "vib_rms_nde": 2.40,
        "motor_current": 33.8,
    },
    "SEAL_LEAK": {
        "label": "机封微渗",
        "flow_rate": 91.5,
        "press_out": 0.268,
        "press_in": 0.014,
        "temp_de": 56.0,
        "temp_nde": 52.0,
        "vib_rms_de": 2.60,
        "vib_rms_nde": 3.70,
        "motor_current": 24.5,
    },
    "STOPPED": {
        "label": "切泵停机",
        "flow_rate": 0.0,
        "press_out": 0.020,
        "press_in": 0.025,
        "temp_de": 32.0,
        "temp_nde": 31.5,
        "vib_rms_de": 0.05,
        "vib_rms_nde": 0.05,
        "motor_current": 0.0,
    },
}

SIS_ALARM_TEMPLATES: list[dict[str, str]] = [
    {
        "id": "tpl_sis_seal_leak",
        "label": "厂区 SIS：机械密封冲洗压差骤降（故障）",
        "source": "SUPERVISORY_SYSTEM",
        "severity": "CRITICAL",
        "code": "SIS-SEAL-LEAK",
        "title": "SIS 监测机械密封冲洗压差跌破 0.05 MPa 下限",
        "detail": "厂区安全仪表系统检测到密封冲洗压差骤降且集液盘液位高报，请现场确认机封状态。",
        "reporter": "厂区 SIS 监管接口",
        "external_ref": "SIS-SIM-SEAL-001",
    },
    {
        "id": "tpl_dcs_suction_dp",
        "label": "车间 DCS：入口 Y 型滤网压差偏高（预警）",
        "source": "SUPERVISORY_SYSTEM",
        "severity": "WARNING",
        "code": "DCS-SUC-DP",
        "title": "DCS 监测泵前吸入滤网压差持续攀升",
        "detail": "入口吸上阻力偏大，存在诱发汽蚀风险，建议排班切换备用滤网并清洗。",
        "reporter": "车间 DCS 系统",
        "external_ref": "DCS-SIM-DP-002",
    },
    {
        "id": "tpl_hse_bearing_hot",
        "label": "安全员巡检：轴承箱红外超温 83℃（故障）",
        "source": "MANUAL_SAFETY",
        "severity": "CRITICAL",
        "code": "HSE-HOT-01",
        "title": "安全员红外复测驱动端轴承箱温度 83.2℃",
        "detail": "现场巡检发现驱动端轴承箱壳体异常发热并伴金属摩擦音。",
        "reporter": "值班安全员",
        "external_ref": "",
    },
]

SCENARIO_PRESETS: list[dict[str, Any]] = [
    {
        "id": "bearing_dry_episode",
        "label": "轴承干磨演进",
        "peak_mode": "BEARING_DRY",
        "peak_frames": 25,
        "ramp_seconds": 180,
        "ramp_end": {
            "flow_rate": 98.5,
            "press_out": 0.308,
            "press_in": 0.021,
            "temp_de": 75.0,
            "temp_nde": 45.2,
            "vib_rms_de": 3.80,
            "vib_rms_nde": 1.40,
            "motor_current": 23.0,
        },
    },
    {
        "id": "cavitation_episode",
        "label": "吸入汽蚀演进",
        "peak_mode": "CAVITATION",
        "peak_frames": 25,
        "ramp_seconds": 180,
        "ramp_end": {
            "flow_rate": 74.0,
            "press_out": 0.265,
            "press_in": -0.032,
            "temp_de": 49.0,
            "temp_nde": 45.0,
            "vib_rms_de": 3.40,
            "vib_rms_nde": 1.80,
            "motor_current": 20.5,
        },
    },
    {
        "id": "overload_episode",
        "label": "口环过载演进",
        "peak_mode": "OVERLOAD",
        "peak_frames": 25,
        "ramp_seconds": 180,
        "ramp_end": {
            "flow_rate": 72.0,
            "press_out": 0.298,
            "press_in": 0.017,
            "temp_de": 63.0,
            "temp_nde": 47.0,
            "vib_rms_de": 2.60,
            "vib_rms_nde": 1.90,
            "motor_current": 29.8,
        },
    },
    {
        "id": "seal_leak_episode",
        "label": "机封渗漏演进",
        "peak_mode": "SEAL_LEAK",
        "peak_frames": 25,
        "ramp_seconds": 180,
        "ramp_end": {
            "flow_rate": 93.0,
            "press_out": 0.272,
            "press_in": 0.016,
            "temp_de": 54.0,
            "temp_nde": 51.0,
            "vib_rms_de": 2.30,
            "vib_rms_nde": 3.55,
            "motor_current": 23.8,
        },
    },
    {
        "id": "normal_baseline",
        "label": "恢复当前正常",
        "peak_mode": "NORMAL",
        "peak_frames": 0,
        "ramp_seconds": 0,
        "ramp_end": {},
    },
]


@dataclass
class VirtualPump:
    device_id: str
    display_name: str
    location: str = ""
    fault_mode: FaultMode = "NORMAL"
    flow_rate: float = 100.4
    press_out: float = 0.312
    press_in: float = 0.022
    temp_de: float = 46.0
    temp_nde: float = 43.6
    vib_rms_de: float = 1.42
    vib_rms_nde: float = 1.15
    motor_current: float = 22.1
    operating_state: str = "NORMAL"
    alarm_code: str = "NONE"
    latest_timestamp: str = ""
    _phase_queue: list[list[Any]] = field(default_factory=list, repr=False)
    _rng: random.Random = field(default_factory=lambda: random.Random(20261124), repr=False)

    def _compute_state_and_alarm(self) -> tuple[str, str]:
        codes: list[str] = []
        if self.temp_de >= 80.0 or self.temp_nde >= 80.0:
            codes.append("TAHH-101")
        elif self.temp_de >= 70.0 or self.temp_nde >= 70.0:
            codes.append("TAH-101")
        if self.vib_rms_de > 4.5 or self.vib_rms_nde > 4.5:
            codes.append("VAHH-102")
        elif self.vib_rms_de > 3.5 or self.vib_rms_nde > 3.5:
            codes.append("VAH-102")
        if self.press_in <= -0.05:
            codes.append("PALL-103")
        elif self.press_in <= -0.02:
            codes.append("PAL-103")
        if self.flow_rate < 85.0 and self.motor_current > 5.0:
            codes.append("FAL-104")
        if self.motor_current > 29.0:
            codes.append("IAHH-105")

        if self.fault_mode == "STOPPED":
            return "TRIP_SHUTDOWN", "NONE"
        if self.press_in <= -0.05 or (self.fault_mode == "CAVITATION" and "FAL-104" in codes):
            return "CRITICAL_CAVITATION", ";".join(codes) or "NONE"
        if any(c in ("TAHH-101", "VAHH-102", "IAHH-105") for c in codes):
            return "WARNING", ";".join(codes)
        if codes:
            return "DEGRADING", ";".join(codes)
        return "NORMAL", "NONE"

    def advance_frame(self, ts_iso: str) -> dict[str, Any]:
        if self._phase_queue:
            head = self._phase_queue[0]
            self.fault_mode = head[1]
            head[0] -= 1
            if head[0] <= 0:
                self._phase_queue.pop(0)
                if not self._phase_queue:
                    self.fault_mode = "NORMAL"

        tgt = FAULT_MODE_META[self.fault_mode]
        alpha = 0.55 if self.fault_mode != "NORMAL" else 0.45

        if self.fault_mode == "STOPPED":
            self.flow_rate = 0.0
            self.press_out = 0.020
            self.press_in = 0.025
            self.temp_de = round(self.temp_de + (tgt["temp_de"] - self.temp_de) * 0.35, 2)
            self.temp_nde = round(self.temp_nde + (tgt["temp_nde"] - self.temp_nde) * 0.35, 2)
            self.vib_rms_de = 0.05
            self.vib_rms_nde = 0.05
            self.motor_current = 0.0
        else:
            self.flow_rate = round(self.flow_rate + (tgt["flow_rate"] - self.flow_rate) * alpha + self._rng.uniform(-0.8, 0.8), 2)
            self.press_out = round(self.press_out + (tgt["press_out"] - self.press_out) * alpha + self._rng.uniform(-0.003, 0.003), 4)
            self.press_in = round(self.press_in + (tgt["press_in"] - self.press_in) * alpha + self._rng.uniform(-0.002, 0.002), 4)
            self.temp_de = round(self.temp_de + (tgt["temp_de"] - self.temp_de) * alpha + self._rng.uniform(-0.3, 0.3), 2)
            self.temp_nde = round(self.temp_nde + (tgt["temp_nde"] - self.temp_nde) * alpha + self._rng.uniform(-0.25, 0.25), 2)
            self.vib_rms_de = round(max(0.05, self.vib_rms_de + (tgt["vib_rms_de"] - self.vib_rms_de) * alpha + self._rng.uniform(-0.08, 0.08)), 3)
            self.vib_rms_nde = round(max(0.05, self.vib_rms_nde + (tgt["vib_rms_nde"] - self.vib_rms_nde) * alpha + self._rng.uniform(-0.06, 0.06)), 3)
            self.motor_current = round(max(0.0, self.motor_current + (tgt["motor_current"] - self.motor_current) * alpha + self._rng.uniform(-0.25, 0.25)), 2)

        self.operating_state, self.alarm_code = self._compute_state_and_alarm()
        self.latest_timestamp = ts_iso
        return {
            "device_id": self.device_id,
            "timestamp": ts_iso,
            "flow_rate": self.flow_rate,
            "press_out": self.press_out,
            "press_in": self.press_in,
            "temp_de": self.temp_de,
            "temp_nde": self.temp_nde,
            "vib_rms_de": self.vib_rms_de,
            "vib_rms_nde": self.vib_rms_nde,
            "motor_current": self.motor_current,
            "operating_state": self.operating_state,
            "alarm_code": self.alarm_code,
        }


def _default_http_post(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"生产接口返回 {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接 {url}: {exc.reason}") from exc


class VirtualPlantSimulator:
    """平行外部现场模拟器：自主维护虚拟设备时序库，并可选扮演 HTTP 网关 / SIS 上报端。"""

    def __init__(
        self,
        *,
        historian_db_path: Path | None = None,
        target_url: str = DEFAULT_TARGET_URL,
        api_key: str = "",
        gateway_push_enabled: bool = False,
        speed_multiplier: float = 0.0,
        seed_hours: int = 12,
        anchor_time_iso: str = DEFAULT_SEED_ANCHOR_ISO,
        http_post_fn: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
    ) -> None:
        self.historian_db_path = Path(historian_db_path or DEFAULT_HISTORIAN_DB_PATH)
        self.target_url = target_url.rstrip("/")
        self.api_key = api_key.strip()
        self.gateway_push_enabled = bool(gateway_push_enabled)
        self.anchor_time_iso = anchor_time_iso
        self._http_post = http_post_fn or _default_http_post

        self._lock = RLock()
        self._stop_event = Event()
        self._wake_event = Event()
        self._thread: Thread | None = None

        self._paused = float(speed_multiplier) <= 0
        self._speed_multiplier = max(1.0, float(speed_multiplier)) if float(speed_multiplier) > 0 else 1.0
        self._sim_clock = self._resolve_anchor_dt()
        self._total_generated = 0
        self._total_pushed = 0
        self._last_error = ""
        self._epoch = 0
        self._active_scenario = "normal_baseline"
        self._sis_alarms: list[dict[str, Any]] = []

        self._pumps: dict[str, VirtualPump] = self._make_fresh_pumps()

        self._init_or_seed_historian(seed_hours=seed_hours)

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def _resolve_anchor_dt(self) -> datetime:
        if str(self.anchor_time_iso).strip().upper() == "NOW":
            return datetime.now().replace(microsecond=0)
        return datetime.fromisoformat(self.anchor_time_iso).replace(microsecond=0)

    @staticmethod
    def _make_fresh_pumps() -> dict[str, VirtualPump]:
        return {
            "PUMP-IS100-80-160-01": VirtualPump(
                device_id="PUMP-IS100-80-160-01",
                display_name="1# 主输送离心泵",
                location="1# 循环水泵房 A列",
                _rng=random.Random(2026112401),
            ),
            "PUMP-IS100-80-160-02": VirtualPump(
                device_id="PUMP-IS100-80-160-02",
                display_name="2# 备用加氢泵",
                location="2# 加氢预处理泵房 B列",
                _rng=random.Random(2026112402),
            ),
        }

    def _ensure_historian_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scada_telemetry (
                device_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                flow_rate REAL NOT NULL,
                press_out REAL NOT NULL,
                press_in REAL NOT NULL,
                temp_de REAL NOT NULL,
                temp_nde REAL NOT NULL,
                vib_rms_de REAL NOT NULL,
                vib_rms_nde REAL NOT NULL,
                motor_current REAL NOT NULL,
                operating_state TEXT NOT NULL DEFAULT 'NORMAL',
                alarm_code TEXT NOT NULL DEFAULT 'NONE',
                PRIMARY KEY (device_id, timestamp)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sim_hist_dev_ts ON scada_telemetry (device_id, timestamp)"
        )

    def _init_or_seed_historian(self, *, seed_hours: int) -> None:
        self.historian_db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            self._ensure_historian_schema(conn)
            row = conn.execute("SELECT COUNT(*), MAX(timestamp) FROM scada_telemetry").fetchone()
            existing_count = int(row[0] or 0) if row else 0
            if existing_count > 0 and row[1]:
                db_max_dt = datetime.fromisoformat(str(row[1]))
                live_now = str(self.anchor_time_iso).strip().upper() == "NOW"
                stale_sec = abs((datetime.now().replace(microsecond=0) - db_max_dt).total_seconds())
                if not (live_now and stale_sec > 300):
                    self._sim_clock = db_max_dt
                    for dev_id, pump in self._pumps.items():
                        last_row = conn.execute(
                            "SELECT * FROM scada_telemetry WHERE device_id = ? ORDER BY timestamp DESC LIMIT 1",
                            (dev_id,),
                        ).fetchone()
                        if last_row is not None:
                            pump.flow_rate = float(last_row[2])
                            pump.press_out = float(last_row[3])
                            pump.press_in = float(last_row[4])
                            pump.temp_de = float(last_row[5])
                            pump.temp_nde = float(last_row[6])
                            pump.vib_rms_de = float(last_row[7])
                            pump.vib_rms_nde = float(last_row[8])
                            pump.motor_current = float(last_row[9])
                            pump.operating_state = str(last_row[10])
                            pump.alarm_code = str(last_row[11])
                            pump.latest_timestamp = str(last_row[1])
                    self._total_generated = existing_count
                    return
        self.reset_plant(seed_hours=seed_hours)

    def reset_plant(self, *, seed_hours: int = 12) -> dict[str, Any]:
        """仅清空并重建模拟器自身独立的历史数据库，绝不触碰任何外部或生产表。"""
        with self._lock:
            self.historian_db_path.parent.mkdir(parents=True, exist_ok=True)
            anchor_dt = self._resolve_anchor_dt()
            hours = max(1, min(48, int(seed_hours)))
            start_dt = anchor_dt - timedelta(hours=hours)

            self._pumps = self._make_fresh_pumps()

            batch: list[tuple[Any, ...]] = []
            cur = start_dt
            while cur <= anchor_dt:
                ts_iso = cur.isoformat()
                for pump in self._pumps.values():
                    f = pump.advance_frame(ts_iso)
                    batch.append(
                        (
                            f["device_id"],
                            f["timestamp"],
                            f["flow_rate"],
                            f["press_out"],
                            f["press_in"],
                            f["temp_de"],
                            f["temp_nde"],
                            f["vib_rms_de"],
                            f["vib_rms_nde"],
                            f["motor_current"],
                            f["operating_state"],
                            f["alarm_code"],
                        )
                    )
                cur += timedelta(seconds=5)

            with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
                self._ensure_historian_schema(conn)
                conn.execute("DELETE FROM scada_telemetry")
                conn.executemany(
                    """
                    INSERT INTO scada_telemetry (
                        device_id, timestamp, flow_rate, press_out, press_in,
                        temp_de, temp_nde, vib_rms_de, vib_rms_nde, motor_current,
                        operating_state, alarm_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    batch,
                )
                conn.commit()

            self._sim_clock = anchor_dt
            self._total_generated = len(batch)
            self._last_error = ""
            self._epoch += 1
            self._active_scenario = "normal_baseline"
            return self.status()

    def apply_scenario(self, scenario_id: str, device_id: str = "") -> dict[str, Any]:
        """注入真实前导历史曲线并按「预警触发 -> 峰值恶化 -> 自动消警留史」自动演进，更新时钟至当前时刻。"""
        preset = next((s for s in SCENARIO_PRESETS if s["id"] == (scenario_id or "").strip()), None)
        if preset is None:
            raise ValueError(f"未知模拟场景预设：{scenario_id}")

        with self._lock:
            target_id = (device_id or "").strip() or next(iter(self._pumps.keys()))
            if target_id not in self._pumps:
                raise ValueError(f"未找到虚拟设备：{device_id}")

            now_dt = datetime.now().replace(microsecond=0)
            anchor_dt = max(now_dt, self._sim_clock + timedelta(seconds=1))
            ramp_sec = int(preset.get("ramp_seconds") or 0)
            ramp_start = anchor_dt - timedelta(seconds=ramp_sec) if ramp_sec > 0 else anchor_dt
            hist_start = anchor_dt - timedelta(hours=2)

            self._pumps = self._make_fresh_pumps()
            batch: list[tuple[Any, ...]] = []

            # Phase 1: [anchor_dt - 2h, ramp_start) 每 5s 一帧平稳基线
            cur = hist_start
            while cur < ramp_start:
                ts_iso = cur.isoformat()
                for pump in self._pumps.values():
                    f = pump.advance_frame(ts_iso)
                    batch.append(
                        (
                            f["device_id"], f["timestamp"], f["flow_rate"], f["press_out"],
                            f["press_in"], f["temp_de"], f["temp_nde"], f["vib_rms_de"],
                            f["vib_rms_nde"], f["motor_current"], f["operating_state"], f["alarm_code"],
                        )
                    )
                cur += timedelta(seconds=5)

            # Phase 2: [ramp_start, anchor_dt] 目标泵 1s/帧线性爬坡进入预警前沿，其余泵保持平稳
            base_vals = FAULT_MODE_META["NORMAL"]
            ramp_end = preset.get("ramp_end") or {}
            cur = ramp_start
            total_steps = max(1, int((anchor_dt - ramp_start).total_seconds()))
            step_idx = 0
            while cur <= anchor_dt:
                ts_iso = cur.isoformat()
                ratio = min(1.0, step_idx / total_steps) if ramp_sec > 0 else 0.0
                for pid, pump in self._pumps.items():
                    if pid == target_id and ramp_end:
                        pump.flow_rate = round(base_vals["flow_rate"] + (ramp_end["flow_rate"] - base_vals["flow_rate"]) * ratio + pump._rng.uniform(-0.5, 0.5), 2)
                        pump.press_out = round(base_vals["press_out"] + (ramp_end["press_out"] - base_vals["press_out"]) * ratio + pump._rng.uniform(-0.002, 0.002), 4)
                        pump.press_in = round(base_vals["press_in"] + (ramp_end["press_in"] - base_vals["press_in"]) * ratio + pump._rng.uniform(-0.002, 0.002), 4)
                        pump.temp_de = round(base_vals["temp_de"] + (ramp_end["temp_de"] - base_vals["temp_de"]) * ratio + pump._rng.uniform(-0.2, 0.2), 2)
                        pump.temp_nde = round(base_vals["temp_nde"] + (ramp_end["temp_nde"] - base_vals["temp_nde"]) * ratio + pump._rng.uniform(-0.2, 0.2), 2)
                        pump.vib_rms_de = round(max(0.05, base_vals["vib_rms_de"] + (ramp_end["vib_rms_de"] - base_vals["vib_rms_de"]) * ratio + pump._rng.uniform(-0.06, 0.06)), 3)
                        pump.vib_rms_nde = round(max(0.05, base_vals["vib_rms_nde"] + (ramp_end["vib_rms_nde"] - base_vals["vib_rms_nde"]) * ratio + pump._rng.uniform(-0.05, 0.05)), 3)
                        pump.motor_current = round(max(0.0, base_vals["motor_current"] + (ramp_end["motor_current"] - base_vals["motor_current"]) * ratio + pump._rng.uniform(-0.2, 0.2)), 2)
                        pump.operating_state, pump.alarm_code = pump._compute_state_and_alarm()
                        pump.latest_timestamp = ts_iso
                        batch.append(
                            (
                                pump.device_id, ts_iso, pump.flow_rate, pump.press_out,
                                pump.press_in, pump.temp_de, pump.temp_nde, pump.vib_rms_de,
                                pump.vib_rms_nde, pump.motor_current, pump.operating_state, pump.alarm_code,
                            )
                        )
                    else:
                        f = pump.advance_frame(ts_iso)
                        batch.append(
                            (
                                f["device_id"], f["timestamp"], f["flow_rate"], f["press_out"],
                                f["press_in"], f["temp_de"], f["temp_nde"], f["vib_rms_de"],
                                f["vib_rms_nde"], f["motor_current"], f["operating_state"], f["alarm_code"],
                            )
                        )
                cur += timedelta(seconds=1)
                step_idx += 1

            with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
                self._ensure_historian_schema(conn)
                conn.execute("DELETE FROM scada_telemetry")
                conn.executemany(
                    """
                    INSERT INTO scada_telemetry (
                        device_id, timestamp, flow_rate, press_out, press_in,
                        temp_de, temp_nde, vib_rms_de, vib_rms_nde, motor_current,
                        operating_state, alarm_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    batch,
                )
                conn.commit()

            peak_mode = str(preset.get("peak_mode") or "NORMAL")
            peak_frames = int(preset.get("peak_frames") or 0)
            target_pump = self._pumps[target_id]
            if peak_frames > 0 and peak_mode != "NORMAL":
                target_pump.fault_mode = peak_mode  # type: ignore[assignment]
                target_pump._phase_queue = [[peak_frames, peak_mode]]
            else:
                target_pump.fault_mode = "NORMAL"
                target_pump._phase_queue = []

            self._sim_clock = anchor_dt
            self._total_generated = len(batch)
            self._last_error = ""
            self._paused = False
            self._speed_multiplier = 1.0
            self._epoch += 1
            self._active_scenario = preset["id"]
            self._wake_event.set()
            return self.status()

    def _auth_headers(self) -> dict[str, str]:
        headers = {
            "X-PHM-Device": "sim-plant-gateway",
            "X-PHM-Simulator": "1",
        }
        if self.api_key:
            headers["X-PHM-Key"] = self.api_key
        return headers

    def _write_historian_frames(self, frames: Sequence[dict[str, Any]]) -> None:
        if not frames:
            return
        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            self._ensure_historian_schema(conn)
            conn.executemany(
                """
                INSERT OR REPLACE INTO scada_telemetry (
                    device_id, timestamp, flow_rate, press_out, press_in,
                    temp_de, temp_nde, vib_rms_de, vib_rms_nde, motor_current,
                    operating_state, alarm_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        f["device_id"],
                        f["timestamp"],
                        f["flow_rate"],
                        f["press_out"],
                        f["press_in"],
                        f["temp_de"],
                        f["temp_nde"],
                        f["vib_rms_de"],
                        f["vib_rms_nde"],
                        f["motor_current"],
                        f["operating_state"],
                        f["alarm_code"],
                    )
                    for f in frames
                ],
            )
            conn.commit()

    def _push_gateway_frames(self, frames: Sequence[dict[str, Any]]) -> int:
        if not frames:
            return 0
        pushed = 0
        for offset in range(0, len(frames), 500):
            chunk = frames[offset : offset + 500]
            self._http_post(
                f"{self.target_url}/api/scada/ingest",
                {"frames": list(chunk)},
                self._auth_headers(),
            )
            pushed += len(chunk)
        self._total_pushed += pushed
        return pushed

    def step_frames(self, frames: int = 1) -> dict[str, Any]:
        """推进模拟时钟 ``frames`` 个 1 秒节拍，写入模拟历史库并在开启推送时发往网关。"""
        count = max(1, min(600, int(frames)))
        generated: list[dict[str, Any]] = []
        with self._lock:
            for _ in range(count):
                self._sim_clock += timedelta(seconds=1)
                ts_iso = self._sim_clock.isoformat()
                for pump in self._pumps.values():
                    generated.append(pump.advance_frame(ts_iso))
            self._write_historian_frames(generated)
            self._total_generated += len(generated)
            push_on = self.gateway_push_enabled

        if push_on:
            try:
                self._push_gateway_frames(generated)
                with self._lock:
                    self._last_error = ""
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
        return self.status()

    def set_pump_fault(self, device_id: str, fault_mode: str, *, emit_immediately: bool = True) -> dict[str, Any]:
        mode = (fault_mode or "").strip().upper()
        if mode not in FAULT_MODE_META:
            raise ValueError(f"不支持的模拟工况：{fault_mode}")
        with self._lock:
            pump = self._pumps.get((device_id or "").strip())
            if pump is None:
                raise ValueError(f"未找到虚拟设备：{device_id}")
            pump.fault_mode = mode  # type: ignore[assignment]
        if emit_immediately:
            return self.step_frames(1)
        return self.status()

    def set_speed(self, speed_multiplier: float) -> dict[str, Any]:
        with self._lock:
            spd = float(speed_multiplier)
            if spd <= 0:
                self._paused = True
            else:
                self._paused = False
                self._speed_multiplier = max(0.5, min(60.0, spd))
            self._wake_event.set()
            return self.status()

    def configure_gateway(
        self,
        *,
        target_url: str | None = None,
        api_key: str | None = None,
        push_enabled: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if target_url is not None and target_url.strip():
                self.target_url = target_url.strip().rstrip("/")
            if api_key is not None:
                self.api_key = api_key.strip()
            if push_enabled is not None:
                self.gateway_push_enabled = bool(push_enabled)
            self._last_error = ""
            return self.status()

    def push_history_to_gateway(self, *, device_id: str = "", hours: int = 12) -> dict[str, Any]:
        """按标准外部网关协议分批推送模拟器最近 N 小时历史帧至生产后端。"""
        with self._lock:
            cutoff_iso = (self._sim_clock - timedelta(hours=max(1, min(24, int(hours))))).isoformat()
            dev = device_id.strip()
        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            conn.row_factory = sqlite3.Row
            if dev:
                rows = conn.execute(
                    "SELECT * FROM scada_telemetry WHERE device_id = ? AND timestamp >= ? ORDER BY timestamp ASC",
                    (dev, cutoff_iso),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scada_telemetry WHERE timestamp >= ? ORDER BY timestamp ASC, device_id ASC",
                    (cutoff_iso,),
                ).fetchall()
        frames = [dict(r) for r in rows]
        pushed = self._push_gateway_frames(frames)
        with self._lock:
            self._last_error = ""
        return {"pushed_frames": pushed}

    def send_sis_alarm(self, template_id: str, device_id: str = "") -> dict[str, Any]:
        tpl = next((t for t in SIS_ALARM_TEMPLATES if t["id"] == template_id), None)
        if tpl is None:
            raise ValueError(f"未知 SIS 报警模板：{template_id}")
        target_dev = device_id.strip() or "PUMP-IS100-80-160-01"
        res = self._http_post(
            f"{self.target_url}/api/incidents/ingest",
            {
                "device_id": target_dev,
                "source": tpl["source"],
                "severity": tpl["severity"],
                "code": tpl["code"],
                "title": tpl["title"],
                "detail": tpl["detail"],
                "reporter": tpl["reporter"],
                "external_ref": tpl["external_ref"],
            },
            self._auth_headers(),
        )
        inc_id = str(res.get("incident_id") or "")
        if inc_id:
            with self._lock:
                self._sis_alarms = [a for a in self._sis_alarms if a.get("incident_id") != inc_id]
                self._sis_alarms.insert(
                    0,
                    {
                        "incident_id": inc_id,
                        "device_id": target_dev,
                        "code": tpl["code"],
                        "title": tpl["title"],
                        "severity": tpl["severity"],
                    },
                )
                self._sis_alarms = self._sis_alarms[:8]
        return res

    def clear_sis_alarm(self, incident_id: str) -> dict[str, Any]:
        inc_id = (incident_id or "").strip()
        if not inc_id:
            raise ValueError("缺少 incident_id")
        res = self._http_post(
            f"{self.target_url}/api/incidents/{inc_id}/resolve",
            {},
            self._auth_headers(),
        )
        with self._lock:
            self._sis_alarms = [a for a in self._sis_alarms if a.get("incident_id") != inc_id]
        return res

    def _compute_tick(self) -> tuple[float, int]:
        if self._paused:
            return 1.0, 0
        spd = float(self._speed_multiplier)
        if spd <= 1.0:
            return round(1.0 / max(0.5, spd), 3), 1
        return 1.0, max(1, round(spd))

    def status(self) -> dict[str, Any]:
        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            meta_row = conn.execute(
                "SELECT COUNT(*), MIN(timestamp), MAX(timestamp) FROM scada_telemetry"
            ).fetchone()
        with self._lock:
            total_rows = int(meta_row[0] or 0) if meta_row else 0
            min_ts = str(meta_row[1] or "") if meta_row else ""
            max_ts = str(meta_row[2] or "") if meta_row else ""
            return {
                "historian_db_path": str(self.historian_db_path.resolve()),
                "historian_table": "scada_telemetry",
                "historian_rows": total_rows,
                "historian_min_time": min_ts,
                "historian_max_time": max_ts,
                "sim_clock": self._sim_clock.isoformat(),
                "paused": self._paused,
                "speed_multiplier": 0.0 if self._paused else self._speed_multiplier,
                "epoch": self._epoch,
                "active_scenario": self._active_scenario,
                "target_url": self.target_url,
                "api_key_configured": bool(self.api_key),
                "gateway_push_enabled": self.gateway_push_enabled,
                "total_generated": self._total_generated,
                "total_pushed": self._total_pushed,
                "last_error": self._last_error,
                "pumps": [
                    {
                        "device_id": p.device_id,
                        "display_name": p.display_name,
                        "location": p.location,
                        "fault_mode": p.fault_mode,
                        "operating_state": p.operating_state,
                        "alarm_code": p.alarm_code,
                        "latest_timestamp": p.latest_timestamp,
                        "flow_rate": p.flow_rate,
                        "press_out": p.press_out,
                        "press_in": p.press_in,
                        "temp_de": p.temp_de,
                        "temp_nde": p.temp_nde,
                        "vib_rms_de": p.vib_rms_de,
                        "vib_rms_nde": p.vib_rms_nde,
                        "motor_current": p.motor_current,
                    }
                    for p in self._pumps.values()
                ],
                "active_sis_alarms": list(self._sis_alarms),
            }

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                tick_sec, frames_n = self._compute_tick()
            if self._wake_event.wait(tick_sec):
                self._wake_event.clear()
                continue
            if self._stop_event.is_set():
                break
            if frames_n > 0:
                try:
                    self.step_frames(frames_n)
                except Exception as exc:
                    with self._lock:
                        self._last_error = str(exc)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._thread = Thread(target=self._run_loop, name="phm-plant-sim", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ---------------- 纯外部只读查询接口（供测试时独立读取模拟库，不依赖生产表） ----------------

    _DEFAULT_THRESHOLDS: dict[str, float] = {
        "temp_warn": 70.0,
        "temp_trip": 80.0,
        "vib_warn": 2.8,
        "vib_trip": 4.5,
        "press_in_warn": -0.02,
        "press_in_trip": -0.05,
        "flow_warn": 75.0,
        "current_high": 28.0,
        "current_low": 8.0,
    }

    _CHANNEL_SPEC: dict[str, dict[str, Any]] = {
        "temp_de": {"col": "temp_de", "label": "驱动端轴承温度", "unit": "℃", "warn_key": "temp_warn", "trip_key": "temp_trip", "dir": "high", "decimals": 1},
        "temp_nde": {"col": "temp_nde", "label": "非驱动端轴承温度", "unit": "℃", "warn_key": "temp_warn", "trip_key": "temp_trip", "dir": "high", "decimals": 1},
        "vib_de": {"col": "vib_rms_de", "label": "驱动端振动 RMS", "unit": "mm/s", "warn_key": "vib_warn", "trip_key": "vib_trip", "dir": "high", "decimals": 2},
        "vib_nde": {"col": "vib_rms_nde", "label": "非驱动端振动 RMS", "unit": "mm/s", "warn_key": "vib_warn", "trip_key": "vib_trip", "dir": "high", "decimals": 2},
        "press_in": {"col": "press_in", "label": "泵入口吸入压力", "unit": "MPa", "warn_key": "press_in_warn", "trip_key": "press_in_trip", "dir": "low", "decimals": 3},
        "press_out": {"col": "press_out", "label": "泵出口排出压力", "unit": "MPa", "warn_key": None, "trip_key": None, "dir": "high", "decimals": 3},
        "flow": {"col": "flow_rate", "label": "输送流量", "unit": "m³/h", "warn_key": "flow_warn", "trip_key": None, "dir": "low", "decimals": 2},
        "current": {"col": "motor_current", "label": "电机三相电流", "unit": "A", "warn_key": "current_high", "trip_key": None, "dir": "high", "decimals": 2},
    }

    @classmethod
    def channel_schemas(cls) -> list[dict[str, Any]]:
        """模拟器独立按相同接口契约宣告各测点危险范围、增速与多通道联动计算指标。"""
        th = cls._DEFAULT_THRESHOLDS
        return [
            {
                "key": "temp_de",
                "label": "驱动端轴承温度",
                "unit": "℃",
                "group": "机械温振",
                "color": "#c4312b",
                "decimals": 1,
                "min_span": 8.0,
                "danger_zones": {"direction": "high", "warn": th["temp_warn"], "trip": th["temp_trip"], "range_text": f"预警 ≥ {th['temp_warn']}℃ · 停机 ≥ {th['temp_trip']}℃"},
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
                "danger_zones": {"direction": "high", "warn": th["temp_warn"], "trip": th["temp_trip"], "range_text": f"预警 ≥ {th['temp_warn']}℃ · 停机 ≥ {th['temp_trip']}℃"},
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
                "danger_zones": {"direction": "high", "warn": th["vib_warn"], "trip": th["vib_trip"], "range_text": f"预警 ≥ {th['vib_warn']} · 停机 ≥ {th['vib_trip']} mm/s"},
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
                "danger_zones": {"direction": "high", "warn": th["vib_warn"], "trip": th["vib_trip"], "range_text": f"预警 ≥ {th['vib_warn']} · 停机 ≥ {th['vib_trip']} mm/s"},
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
                "danger_zones": {"direction": "low", "warn": th["press_in_warn"], "trip": th["press_in_trip"], "range_text": f"汽蚀预警 ≤ {th['press_in_warn']} · 危险 ≤ {th['press_in_trip']} MPa"},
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
                "danger_zones": {"direction": "low", "warn": th["flow_warn"], "trip": None, "range_text": f"低流量喘振预警 < {th['flow_warn']} m³/h"},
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
                "danger_zones": {"direction": "high", "warn": th["current_high"], "trip": th["current_high"] + 4.0, "range_text": f"空载底线 < {th['current_low']}A · 过载 ≥ {th['current_high']}A"},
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

    @staticmethod
    def _parse_bound(raw: str, anchor: datetime, *, prefer_past: bool = False) -> datetime:
        text = (raw or "").strip()
        if not text:
            raise ValueError("时间端点不能为空")
        m_rel = re.match(r"^[+-]?(\d+(?:\.\d+)?)\s*([smhd])$", text, re.IGNORECASE)
        if m_rel:
            sec = float(m_rel.group(1)) * {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[m_rel.group(2).lower()]
            return (anchor - timedelta(seconds=sec)).replace(microsecond=0)
        m_hms = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", text)
        if m_hms:
            hh, mm, ss = int(m_hms.group(1)), int(m_hms.group(2)), int(m_hms.group(3) or "0")
            dt = datetime(anchor.year, anchor.month, anchor.day, hh, mm, ss)
            if prefer_past and dt > anchor:
                dt -= timedelta(days=1)
            return dt
        norm = text.replace(" ", "T")
        if len(norm) == 16:
            norm += ":00"
        return datetime.fromisoformat(norm).replace(microsecond=0)

    @staticmethod
    def _format_row(r: sqlite3.Row) -> dict[str, Any]:
        ts = str(r["timestamp"])
        return {
            "ts": ts,
            "t": ts[5:19].replace("T", " "),
            "hms": ts[11:19],
            "flow": round(float(r["flow_rate"]), 2),
            "press_out": round(float(r["press_out"]), 3),
            "press_in": round(float(r["press_in"]), 3),
            "temp_de": round(float(r["temp_de"]), 1),
            "temp_nde": round(float(r["temp_nde"]), 1),
            "vib_de": round(float(r["vib_rms_de"]), 2),
            "vib_nde": round(float(r["vib_rms_nde"]), 2),
            "current": round(float(r["motor_current"]), 2),
            "state": str(r["operating_state"]),
            "alarm": str(r["alarm_code"] or "NONE"),
        }

    def query_devices(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            conn.row_factory = sqlite3.Row
            for pump in self._pumps.values():
                meta = conn.execute(
                    "SELECT COUNT(*) AS cnt, MIN(timestamp) AS min_t, MAX(timestamp) AS max_t FROM scada_telemetry WHERE device_id = ?",
                    (pump.device_id,),
                ).fetchone()
                last_row = conn.execute(
                    "SELECT * FROM scada_telemetry WHERE device_id = ? ORDER BY timestamp DESC LIMIT 1",
                    (pump.device_id,),
                ).fetchone()
                latest_pt = self._format_row(last_row) if last_row is not None else None
                result.append(
                    {
                        "device_id": pump.device_id,
                        "display_name": pump.display_name,
                        "location": pump.location,
                        "fault_mode": pump.fault_mode,
                        "point_count": int(meta["cnt"] or 0) if meta else 0,
                        "min_time": str(meta["min_t"] or "") if meta else "",
                        "max_time": str(meta["max_t"] or "") if meta else "",
                        "latest_state": latest_pt["state"] if latest_pt else pump.operating_state,
                        "latest_alarm": latest_pt["alarm"] if latest_pt else pump.alarm_code,
                        "latest_point": latest_pt,
                        "freshness": "ONLINE" if not self._paused else "DELAYED",
                        "age_seconds": 0,
                        "operational_mode": "ACTIVE",
                        "source": "simulator",
                        "source_domain": "SIMULATOR",
                        "channels": self.channel_schemas(),
                    }
                )
        return result

    @staticmethod
    def _aligned_m4_downsample(items: list[dict[str, Any]], *, max_points: int = 1200) -> list[dict[str, Any]]:
        """绝对整点对齐 M4 降采样：桶边界仅由绝对时间戳整除决定，彻底消除滑窗奇偶抽样闪烁。"""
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

    def query_frames_after(self, device_id: str, after_ts: str = "", *, limit: int = 60) -> dict[str, Any]:
        """增量查询严格晚于 after_ts 的新帧，用于 SSE 实时推送。"""
        devs = self.query_devices()
        dev = next((d for d in devs if d["device_id"] == device_id.strip()), None)
        if dev is None:
            return {"device_id": device_id, "frames": [], "device_meta": None}
        lim = max(1, min(300, int(limit)))
        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            conn.row_factory = sqlite3.Row
            if after_ts.strip():
                rows = conn.execute(
                    "SELECT * FROM scada_telemetry WHERE device_id = ? AND timestamp > ? ORDER BY timestamp ASC LIMIT ?",
                    (dev["device_id"], after_ts.strip(), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scada_telemetry WHERE device_id = ? ORDER BY timestamp DESC LIMIT 1",
                    (dev["device_id"],),
                ).fetchall()
        frames = [{k: v for k, v in self._format_row(r).items() if k != "alarm"} for r in rows]
        return {"device_id": dev["device_id"], "frames": frames, "device_meta": dev, "epoch": self._epoch}

    def query_series(
        self,
        device_id: str,
        *,
        mode: str = "live",
        start_time: str = "",
        end_time: str = "",
        lookback_minutes: int | None = None,
        exact_window: bool = False,
        max_buckets: int = 1200,
    ) -> dict[str, Any]:
        devs = self.query_devices()
        dev = next((d for d in devs if d["device_id"] == device_id.strip()), None)
        if dev is None:
            raise LookupError(f"模拟器中不存在设备：{device_id}")

        min_dt = datetime.fromisoformat(dev["min_time"]) if dev["min_time"] else self._sim_clock
        max_dt = datetime.fromisoformat(dev["max_time"]) if dev["max_time"] else self._sim_clock
        s_raw = (start_time or "").strip()
        e_raw = (end_time or "").strip()
        raw_mode = "inspect" if (mode == "inspect" or exact_window or e_raw) else "live"

        if raw_mode == "live" and not exact_window:
            end_dt = max_dt
            if s_raw:
                start_dt = self._parse_bound(s_raw, end_dt, prefer_past=True)
            else:
                start_dt = max(min_dt, end_dt - timedelta(minutes=max(1, int(lookback_minutes or 30))))
            is_live = True
        else:
            end_dt = self._parse_bound(e_raw, max_dt, prefer_past=not exact_window) if e_raw else max_dt
            if s_raw:
                start_dt = self._parse_bound(s_raw, end_dt, prefer_past=not exact_window)
            elif lookback_minutes is not None:
                ref = end_dt - timedelta(minutes=max(1, int(lookback_minutes)))
                start_dt = ref if exact_window else max(min_dt, ref)
            else:
                start_dt = min_dt
            if end_dt < start_dt:
                raise ValueError("结束时刻不能早于起始时刻")
            is_live = False

        s_iso = start_dt.isoformat()
        e_iso = end_dt.isoformat()
        span_min = max(1, round((end_dt - start_dt).total_seconds() / 60))

        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM scada_telemetry WHERE device_id = ? AND timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC",
                (dev["device_id"], s_iso, e_iso),
            ).fetchall()

        raw_count = len(rows)
        if raw_count == 0:
            sampled: list[dict[str, Any]] = []
        else:
            formatted = [{k: v for k, v in self._format_row(r).items() if k != "alarm"} for r in rows]
            sampled = self._aligned_m4_downsample(formatted, max_points=max_buckets)

        return {
            "device_id": dev["device_id"],
            "mode": raw_mode,
            "start_time": s_iso,
            "end_time": e_iso,
            "lookback_minutes": lookback_minutes or span_min,
            "span_minutes": span_min,
            "is_live": is_live,
            "device_bounds": {"min_time": dev["min_time"], "max_time": dev["max_time"], "total_points": dev["point_count"]},
            "raw_points": raw_count,
            "latest_point": dev["latest_point"],
            "thresholds": dict(self._DEFAULT_THRESHOLDS),
            "channels": self.channel_schemas(),
            "series": sampled,
            "device_status": {
                "freshness": dev["freshness"],
                "age_seconds": 0,
                "operational_mode": "ACTIVE",
                "display_name": dev["display_name"],
                "location": dev["location"],
            },
            "source_domain": "SIMULATOR",
        }

    def query_channel_metrics(
        self,
        device_id: str,
        channel: str,
        *,
        start_time: str = "",
        end_time: str = "",
    ) -> dict[str, Any]:
        spec = self._CHANNEL_SPEC.get((channel or "").strip())
        if spec is None:
            raise ValueError(f"不支持的数据通道：{channel}")
        devs = self.query_devices()
        dev = next((d for d in devs if d["device_id"] == device_id.strip()), None)
        anchor = datetime.fromisoformat(dev["max_time"]) if (dev and dev["max_time"]) else self._sim_clock
        s_dt = self._parse_bound(start_time, anchor, prefer_past=False) if start_time.strip() else (anchor - timedelta(minutes=30))
        e_dt = self._parse_bound(end_time, anchor, prefer_past=False) if end_time.strip() else anchor
        if e_dt < s_dt:
            raise ValueError("结束时刻不能早于起始时刻")

        warn_th = self._DEFAULT_THRESHOLDS[spec["warn_key"]] if spec["warn_key"] else None
        trip_th = self._DEFAULT_THRESHOLDS[spec["trip_key"]] if spec["trip_key"] else None

        with sqlite3.connect(self.historian_db_path, timeout=30, check_same_thread=False) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT timestamp, {spec['col']} AS val FROM scada_telemetry WHERE device_id = ? AND timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC",
                (device_id.strip(), s_dt.isoformat(), e_dt.isoformat()),
            ).fetchall()

        base = {
            "device_id": device_id.strip(),
            "channel": channel.strip(),
            "label": spec["label"],
            "unit": spec["unit"],
            "start_time": s_dt.isoformat(),
            "end_time": e_dt.isoformat(),
            "sample_count": len(rows),
            "warn_threshold": warn_th,
            "trip_threshold": trip_th,
        }
        if not rows:
            return {
                **base,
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

        vals = [float(r["val"]) for r in rows]
        tss = [str(r["timestamp"]) for r in rows]
        min_idx = min(range(len(vals)), key=vals.__getitem__)
        max_idx = max(range(len(vals)), key=vals.__getitem__)
        mean_v = sum(vals) / len(vals)
        med_v = float(statistics.median(vals))
        std_v = math.sqrt(sum((v - mean_v) ** 2 for v in vals) / len(vals)) if len(vals) > 1 else 0.0
        cv_pct = round((std_v / abs(mean_v)) * 100.0, 2) if abs(mean_v) > 1e-9 else 0.0

        t0 = datetime.fromisoformat(tss[0])
        x_mins = [(datetime.fromisoformat(ts) - t0).total_seconds() / 60.0 for ts in tss]
        slope_per_min = 0.0
        if len(x_mins) >= 2 and x_mins[-1] > 0:
            xm = sum(x_mins) / len(x_mins)
            denom = sum((x - xm) ** 2 for x in x_mins)
            if denom > 1e-9:
                slope_per_min = sum((x - xm) * (y - mean_v) for x, y in zip(x_mins, vals)) / denom

        if spec["dir"] == "high":
            bw = sum(1 for v in vals if warn_th is not None and v >= warn_th)
            bt = sum(1 for v in vals if trip_th is not None and v >= trip_th)
        else:
            bw = sum(1 for v in vals if warn_th is not None and v <= warn_th)
            bt = sum(1 for v in vals if trip_th is not None and v <= trip_th)

        trend = "平稳" if abs(slope_per_min) < 1e-4 else (f"上升 (+{slope_per_min:.3f} {spec['unit']}/min)" if slope_per_min > 0 else f"下降 ({slope_per_min:.3f} {spec['unit']}/min)")
        dec = spec["decimals"]
        return {
            **base,
            "latest": round(vals[-1], dec),
            "latest_ts": tss[-1],
            "min": round(vals[min_idx], dec),
            "min_ts": tss[min_idx],
            "max": round(vals[max_idx], dec),
            "max_ts": tss[max_idx],
            "mean": round(mean_v, dec),
            "median": round(med_v, dec),
            "std": round(std_v, dec),
            "range": round(vals[max_idx] - vals[min_idx], dec),
            "cv_pct": cv_pct,
            "slope_per_min": round(slope_per_min, 4),
            "trend": trend,
            "breach_warn_count": bw,
            "breach_trip_count": bt,
            "breach_ratio_pct": round((bw / len(vals)) * 100.0, 1),
        }


__all__ = [
    "DEFAULT_HISTORIAN_DB_PATH",
    "DEFAULT_SEED_ANCHOR_ISO",
    "DEFAULT_TARGET_URL",
    "FAULT_MODE_META",
    "SCENARIO_PRESETS",
    "SIS_ALARM_TEMPLATES",
    "VirtualPlantSimulator",
    "VirtualPump",
]
