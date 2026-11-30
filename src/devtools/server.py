"""无头平行外部现场接口模拟器 HTTP 服务（默认绑定 127.0.0.1:8769，零前端 UI、零生产内部依赖）。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any, Literal
import urllib.request

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from src.devtools.plant_simulator import (
    DEFAULT_SEED_ANCHOR_ISO,
    DEFAULT_TARGET_URL,
    FAULT_MODE_META,
    SCENARIO_PRESETS,
    SIS_ALARM_TEMPLATES,
    VirtualPlantSimulator,
)


class SimActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "set_speed",
        "step_frames",
        "set_pump_fault",
        "apply_scenario",
        "configure_gateway",
        "push_history",
        "send_sis_alarm",
        "clear_sis_alarm",
        "reset_plant",
    ]
    speed_multiplier: float = Field(default=1.0, ge=0.0, le=60.0)
    frames: int = Field(default=1, ge=1, le=600)
    device_id: str = Field(default="", max_length=80)
    fault_mode: str = Field(default="NORMAL", max_length=40)
    scenario_id: str = Field(default="", max_length=80)
    emit_immediately: bool = True
    target_url: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=128)
    push_enabled: bool | None = None
    hours: int = Field(default=12, ge=1, le=24)
    template_id: str = Field(default="", max_length=80)
    incident_id: str = Field(default="", max_length=80)
    seed_hours: int = Field(default=12, ge=1, le=48)


def _probe_target_ping(target_url: str) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(f"{target_url.rstrip('/')}/api/lan/ping", timeout=1.0) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return {"reachable": True, "version": data.get("version", "")}
    except Exception as exc:
        return {"reachable": False, "error": str(exc)}
    return {"reachable": False, "error": "status != 200"}


def create_devtools_app(
    *,
    historian_db_path: Path | None = None,
    target_url: str = DEFAULT_TARGET_URL,
    api_key: str = "",
    gateway_push_enabled: bool = False,
    auto_start: bool = False,
    anchor_time_iso: str = DEFAULT_SEED_ANCHOR_ISO,
    http_post_fn=None,
) -> FastAPI:
    sim = VirtualPlantSimulator(
        historian_db_path=historian_db_path,
        target_url=target_url,
        api_key=api_key,
        gateway_push_enabled=gateway_push_enabled,
        speed_multiplier=1.0 if auto_start else 0.0,
        anchor_time_iso=anchor_time_iso,
        http_post_fn=http_post_fn,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        sim.start()
        try:
            yield
        finally:
            sim.stop()

    app = FastAPI(title="CentriPump Headless Plant Simulator", lifespan=_lifespan)
    app.state.simulator = sim

    def _snapshot(extra: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "simulator": sim.status(),
            "fault_modes": [{"id": k, "label": v["label"]} for k, v in FAULT_MODE_META.items()],
            "scenarios": [{"id": s["id"], "label": s["label"]} for s in SCENARIO_PRESETS],
            "sis_templates": SIS_ALARM_TEMPLATES,
            "target": _probe_target_ping(sim.target_url),
            **(extra or {}),
        }

    @app.get("/")
    def sim_root_info() -> dict[str, Any]:
        return {
            "service": "centripump-plant-simulator",
            "version": "0.29.0",
            "mode": "headless",
            "docs": "docs/simulator.md",
            "fault_modes": [{"id": k, "label": v["label"]} for k, v in FAULT_MODE_META.items()],
            "scenarios": [{"id": s["id"], "label": s["label"]} for s in SCENARIO_PRESETS],
            "sis_templates": SIS_ALARM_TEMPLATES,
            "endpoints": [
                "GET /api/sim/ping",
                "GET /api/sim/state",
                "GET /api/sim/devices",
                "GET /api/sim/series",
                "GET /api/sim/delta",
                "GET /api/sim/stream",
                "GET /api/sim/channel-metrics",
                "POST /api/sim/action",
            ],
        }

    @app.get("/api/sim/ping")
    def get_sim_ping() -> dict[str, Any]:
        snap = sim.status()
        return {
            "service": "centripump-plant-simulator",
            "version": "0.29.0",
            "mode": "headless",
            "historian_db_path": snap["historian_db_path"],
            "historian_table": snap["historian_table"],
            "gateway_push_enabled": snap["gateway_push_enabled"],
            "paused": snap["paused"],
            "speed_multiplier": snap["speed_multiplier"],
            "epoch": snap["epoch"],
            "active_scenario": snap["active_scenario"],
            "target_url": snap["target_url"],
            "fault_modes": [{"id": k, "label": v["label"]} for k, v in FAULT_MODE_META.items()],
            "scenarios": [{"id": s["id"], "label": s["label"]} for s in SCENARIO_PRESETS],
            "sis_templates": SIS_ALARM_TEMPLATES,
            "active_sis_alarms": snap["active_sis_alarms"],
            "pumps": [
                {
                    "device_id": p["device_id"],
                    "display_name": p["display_name"],
                    "location": p.get("location", ""),
                    "fault_mode": p["fault_mode"],
                    "operating_state": p["operating_state"],
                }
                for p in snap["pumps"]
            ],
        }

    @app.get("/api/sim/state")
    @app.get("/api/dev/state")
    def get_sim_state() -> dict[str, Any]:
        return _snapshot()

    @app.get("/api/sim/devices")
    def get_sim_devices() -> list[dict[str, Any]]:
        return sim.query_devices()

    @app.get("/api/sim/series")
    def get_sim_series(
        device_id: str = Query(default="", max_length=80),
        mode: str = Query(default="live", max_length=16),
        start_time: str = Query(default="", max_length=64),
        end_time: str = Query(default="", max_length=64),
        lookback_minutes: int | None = Query(default=None, ge=1, le=43200),
        exact_window: bool = Query(default=False),
    ) -> dict[str, Any]:
        devs = sim.query_devices()
        target_dev = device_id.strip() or (devs[0]["device_id"] if devs else "")
        try:
            return sim.query_series(
                target_dev,
                mode=mode,
                start_time=start_time,
                end_time=end_time,
                lookback_minutes=lookback_minutes,
                exact_window=exact_window,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/sim/delta")
    def get_sim_delta(
        device_id: str = Query(default="", max_length=80),
        after_ts: str = Query(default="", max_length=64),
        limit: int = Query(default=60, ge=1, le=300),
    ) -> dict[str, Any]:
        devs = sim.query_devices()
        target_dev = device_id.strip() or (devs[0]["device_id"] if devs else "")
        return sim.query_frames_after(target_dev, after_ts=after_ts, limit=limit)

    @app.get("/api/sim/stream")
    async def stream_sim_frames(
        request: Request,
        device_id: str = Query(default="", max_length=80),
        after_ts: str = Query(default="", max_length=64),
        max_events: int = Query(default=0, ge=0, le=500),
    ) -> StreamingResponse:
        devs = sim.query_devices()
        target_dev = device_id.strip() or (devs[0]["device_id"] if devs else "")

        async def _event_gen():
            cursor = after_ts.strip()
            start_epoch = sim.epoch
            sent = 0
            idle_ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                cur_epoch = sim.epoch
                if cur_epoch != start_epoch:
                    yield f"event: reset\ndata: {json.dumps({'epoch': cur_epoch})}\n\n"
                    break
                delta = await asyncio.to_thread(sim.query_frames_after, target_dev, cursor, limit=60)
                frames = delta.get("frames") or []
                meta = delta.get("device_meta")
                if frames:
                    idle_ticks = 0
                    for pt in frames:
                        cursor = str(pt["ts"])
                        payload = json.dumps({"device_id": target_dev, "point": pt, "device_meta": meta}, ensure_ascii=False)
                        yield f"event: frame\ndata: {payload}\n\n"
                        sent += 1
                        if max_events > 0 and sent >= max_events:
                            return
                else:
                    idle_ticks += 1
                    if idle_ticks >= 40:
                        idle_ticks = 0
                        yield ": keepalive\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/sim/channel-metrics")
    def get_sim_channel_metrics(
        device_id: str = Query(min_length=1, max_length=80),
        channel: str = Query(min_length=1, max_length=32),
        start_time: str = Query(default="", max_length=64),
        end_time: str = Query(default="", max_length=64),
    ) -> dict[str, Any]:
        try:
            return sim.query_channel_metrics(
                device_id.strip(),
                channel.strip(),
                start_time=start_time,
                end_time=end_time,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/sim/action")
    @app.post("/api/dev/action")
    def post_sim_action(req: SimActionRequest) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        try:
            if req.action == "set_speed":
                sim.set_speed(req.speed_multiplier)
            elif req.action == "step_frames":
                sim.step_frames(req.frames)
            elif req.action == "set_pump_fault":
                sim.set_pump_fault(
                    req.device_id,
                    req.fault_mode,
                    emit_immediately=req.emit_immediately,
                )
            elif req.action == "apply_scenario":
                sim.apply_scenario(req.scenario_id, req.device_id)
            elif req.action == "configure_gateway":
                sim.configure_gateway(
                    target_url=req.target_url or None,
                    api_key=req.api_key,
                    push_enabled=req.push_enabled,
                )
            elif req.action == "push_history":
                extra["push_result"] = sim.push_history_to_gateway(
                    device_id=req.device_id,
                    hours=req.hours,
                )
            elif req.action == "send_sis_alarm":
                extra["sis_result"] = sim.send_sis_alarm(req.template_id, req.device_id)
            elif req.action == "clear_sis_alarm":
                extra["sis_cleared"] = sim.clear_sis_alarm(req.incident_id)
            elif req.action == "reset_plant":
                sim.reset_plant(seed_hours=req.seed_hours)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _snapshot(extra)

    return app


__all__ = ["create_devtools_app"]
