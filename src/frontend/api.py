"""CentriPump-PHM 生产级局域网后端 API（纯在线实时采集、监管接入、诊断归档与运维审计）。"""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import secrets
from threading import Event, RLock, Thread
import time as time_mod
from typing import Any, Literal
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from src.centripump_phm import __version__
from src.core.logger import LOG_FILE, get_logger, log_context
from src.frontend.db_connector import (
    DeviceDbSyncManager,
    probe_upstream_database,
)
from src.frontend.incidents import (
    IncidentStore,
    _evaluate_records_alert,
    compute_channel_window_metrics,
    effective_thresholds,
    enrich_incidents_with_live_state,
    evaluate_and_latch_scada_incidents,
    format_incidents_csv,
    format_series_csv,
    list_scada_devices,
    query_device_scada_series,
    query_scada_frames_after,
    resolve_end_and_lookback,
)
from src.frontend.lan import (
    DEFAULT_DISCOVERY_PORT,
    DEFAULT_LAN_PORT,
    SESSION_COOKIE_NAME,
    MobileSessionTracker,
    detect_lan_ip,
    issue_session_token,
    load_or_create_lan_key,
    save_lan_key,
    verify_lan_key,
    verify_session_token,
)
from src.frontend.ops_store import (
    AuditStore,
    DeviceRegistryStore,
    SettingsStore,
    WorkOrderStore,
    classify_freshness,
    format_audit_logs_csv,
    format_work_orders_csv,
    tail_app_log,
)
from src.frontend.qr_svg import render_qr_svg
from src.frontend.protocol import build_default_channel_schemas, build_ticket_schema
from src.frontend.telemetry_store import (
    count_live_telemetry,
    delete_device_telemetry,
    ingest_scada_frames,
    prune_telemetry_older_than,
)
from src.schemas.state import DiagnosisState, ImageRef, create_initial_state
from src.utils.config_loader import PROJECT_PATH, settings
from src.utils.llm_config import (
    get_public_llm_settings,
    resolve_llm_config_path,
    test_provider_connection,
    update_provider_config,
)
from src.utils.llm_errors import classify_fatal_error

logger = get_logger(__name__)

WEB_DIR = Path(__file__).resolve().parent / "web"
CONSOLE_DIR = Path(__file__).resolve().parent / "console"
GUIDE_PATH = PROJECT_PATH / "data" / "manuals" / "industrial_centrifugal_pump_guide.md"
RUNTIME_DIR = PROJECT_PATH / "data" / "frontend_jobs"
MAX_LIVE_JOB_CACHE = 200

PIPELINE_STAGE_META: tuple[tuple[str, str], ...] = (
    ("engineer_text", "语义解析"),
    ("data", "时序分析"),
    ("safety_notice", "安全校验"),
    ("vision", "视觉识别"),
    ("evidence_merge", "证据融合"),
    ("manual", "规程检索"),
    ("reasoner", "综合归因"),
    ("assistant_reply", "生成答复"),
    ("rule_reviewer", "格式护栏"),
    ("archiver", "归档保存"),
)
_NEXT_SEQUENTIAL_STAGE = {
    "evidence_merge": "manual",
    "manual": "reasoner",
    "reasoner": "assistant_reply",
    "assistant_reply": "rule_reviewer",
    "rule_reviewer": "archiver",
}
_FAILURE_MODE_LABELS = {
    "NORMAL": "正常",
    "BEARING_DEGRADATION": "轴承退化",
    "CAVITATION": "吸入汽蚀",
    "MOTOR_OVERLOAD": "电机过载",
    "SEAL_LEAK": "机封渗漏",
    "HYDRAULIC_IMBALANCE": "水力失衡",
    "INSUFFICIENT_EVIDENCE": "证据不足",
    "QA_DIRECT": "规程直答",
    "UNKNOWN": "待归因",
}
_ALERT_SEVERITY_LABELS = {"DANGER": "高危", "NOTICE": "注意", "NONE": "正常"}


def _to_plain(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return obj
    return {}


def _summarize_node_outcome(node_name: str, node_out: Any, state_hint: DiagnosisState | None = None) -> tuple[str, str, str]:
    """根据节点输出提取 (status, detail, stream_reply_text)。"""
    payload = _to_plain(node_out)
    if node_name == "engineer_text":
        et = _to_plain(payload.get("engineer_text")) or (_to_plain(state_hint.engineer_text) if state_hint else {})
        st = et.get("status", "")
        if st == "EMPTY":
            return "skipped", "无文字", ""
        if st == "FAILED":
            return "done", "降级", ""
        obs = et.get("observations") or []
        return "done", f"{len(obs)} 项描述" if obs else "已解析", ""
    if node_name == "data":
        dt = _to_plain(payload.get("data")) or (_to_plain(state_hint.data) if state_hint else {})
        q = _to_plain(dt.get("quality"))
        qst = q.get("status", "")
        if qst == "EMPTY":
            return "skipped", "无时序", ""
        if qst == "FAILED":
            return "done", "异常", ""
        pts = int(q.get("total_points") or 0)
        flags = dt.get("threshold_flags") or []
        return "done", (f"{pts} 帧 · {len(flags)} 条规则" if flags else f"{pts} 帧"), ""
    if node_name == "vision":
        vs = _to_plain(payload.get("vision")) or (_to_plain(state_hint.vision) if state_hint else {})
        vst = vs.get("status", "")
        if vst == "NO_IMAGE":
            return "skipped", "无图片", ""
        if vst == "FAILED":
            return "done", "失败", ""
        findings = vs.get("findings") or []
        if findings:
            return "done", f"检出 {len(findings)} 处缺陷", ""
        return "done", "已识别图片", ""
    if node_name == "evidence_merge":
        wf = _to_plain(payload.get("workflow")) or (_to_plain(state_hint.workflow) if state_hint else {})
        srcs = wf.get("evidence_sources") or []
        return "done", f"{len(srcs)} 类证据", ""
    if node_name == "manual":
        mn = _to_plain(payload.get("manual")) or (_to_plain(state_hint.manual) if state_hint else {})
        mst = mn.get("status", "")
        evs = mn.get("evidences") or []
        if mst == "NO_HIT":
            return "done", "无命中", ""
        if mst == "FAILED":
            return "done", "降级", ""
        return "done", f"命中 {len(evs)} 条", ""
    if node_name == "reasoner":
        rs = _to_plain(payload.get("reasoning")) or (_to_plain(state_hint.reasoning) if state_hint else {})
        prop = _to_plain(rs.get("proposal"))
        if not prop and not rs.get("error"):
            return "skipped", "短链跳过", ""
        fm = prop.get("failure_mode") or "UNKNOWN"
        return "done", _FAILURE_MODE_LABELS.get(str(fm), str(fm)), ""
    if node_name == "safety_notice":
        if state_hint is not None and state_hint.data.quality.status not in ("OK", "PARTIAL"):
            return "skipped", "无时序", ""
        al = _to_plain(payload.get("alert")) or (_to_plain(state_hint.alert) if state_hint else {})
        sev = str(al.get("severity") or "NONE")
        triggers = al.get("hard_triggers") or []
        if sev == "DANGER":
            return "done", f"紧急 · {len(triggers)} 项", ""
        if sev == "NOTICE":
            return "done", f"注意 · {len(triggers)} 项", ""
        return "done", "指标正常", ""
    if node_name == "assistant_reply":
        ss = _to_plain(payload.get("session")) or (_to_plain(state_hint.session) if state_hint else {})
        turns = ss.get("turns") or []
        last = _to_plain(turns[-1]) if turns else {}
        chain = last.get("logic_chain") or []
        reply = str(last.get("assistant_reply") or "")
        return "done", f"{len(chain)} 步逻辑", reply
    if node_name == "rule_reviewer":
        ss = _to_plain(payload.get("session")) or (_to_plain(state_hint.session) if state_hint else {})
        turns = ss.get("turns") or []
        last = _to_plain(turns[-1]) if turns else {}
        rr = _to_plain(last.get("rule_review"))
        rst = rr.get("status", "")
        detail = "格式异常" if rst == "CONFLICT_NOTED" else ("降级" if rst == "DEGRADED" else "格式通过")
        return "done", detail, ""
    if node_name == "archiver":
        return "done", "已存档", ""
    return "done", "", ""


def _build_initial_process_steps(state: DiagnosisState, has_new_images: bool = False) -> list[dict[str, Any]]:
    has_win = bool(state.context.start_time and state.context.end_time)
    has_img = has_new_images or bool(state.context.image_refs)
    now_mono = time_mod.monotonic()
    steps: list[dict[str, Any]] = []
    for node_id, label in PIPELINE_STAGE_META:
        if node_id == "engineer_text":
            st, start_t = "running", now_mono
        elif node_id == "data":
            st, start_t = ("running", now_mono) if has_win else ("skipped", 0.0)
        elif node_id == "safety_notice":
            st, start_t = ("pending", 0.0) if has_win else ("skipped", 0.0)
        elif node_id == "vision":
            st, start_t = ("running", now_mono) if has_img else ("skipped", 0.0)
        else:
            st, start_t = "pending", 0.0
        detail = (
            "无时序"
            if (node_id in ("data", "safety_notice") and st == "skipped")
            else ("无图片" if (node_id == "vision" and st == "skipped") else "")
        )
        steps.append(
            {
                "node": node_id,
                "label": label,
                "status": st,
                "detail": detail,
                "elapsed_ms": 0,
                "_started_mono": start_t,
            }
        )
    return steps


def _public_process_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "node": item["node"],
            "label": item["label"],
            "status": item["status"],
            "detail": item.get("detail", ""),
            "elapsed_ms": int(item.get("elapsed_ms") or 0),
        }
        for item in steps
    ]


def _synthesize_completed_steps(state: DiagnosisState, stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stage_ms_by_node: dict[str, int] = {}
    for row in stages:
        ag = str(row.get("agent") or "")
        st = str(row.get("stage") or "")
        ms = int(row.get("elapsed_ms") or 0)
        if ag == "vision":
            stage_ms_by_node["vision"] = stage_ms_by_node.get("vision", 0) + ms
        elif ag == "data_agent":
            stage_ms_by_node["data"] = stage_ms_by_node.get("data", 0) + ms
        elif ag == "manual":
            stage_ms_by_node["manual"] = stage_ms_by_node.get("manual", 0) + ms
        elif st == "engineer_text":
            stage_ms_by_node["engineer_text"] = ms
        elif st == "reasoner":
            stage_ms_by_node["reasoner"] = ms
        elif st == "assistant_turn":
            stage_ms_by_node["assistant_reply"] = ms
        elif st == "review:rule_reviewer":
            stage_ms_by_node["rule_reviewer"] = ms

    result: list[dict[str, Any]] = []
    for node_id, label in PIPELINE_STAGE_META:
        st, detail, _ = _summarize_node_outcome(node_id, {}, state_hint=state)
        result.append(
            {
                "node": node_id,
                "label": label,
                "status": st,
                "detail": detail,
                "elapsed_ms": stage_ms_by_node.get(node_id, 0),
            }
        )
    return result


class LanAuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=256)


class ImageUploadItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    data_url: str = Field(min_length=16, max_length=1_500_000)


class FileAttachmentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    mime_type: str = Field(default="text/plain", max_length=120)
    content_text: str = Field(default="", max_length=32000)
    size_bytes: int = Field(default=0, ge=0, le=10_000_000)


class DiagnoseSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(default_factory=lambda: uuid4().hex, min_length=6, max_length=80)
    device_id: str = Field(default="", max_length=80)
    user_query: str = Field(default="", max_length=4000)
    start_time: str = ""
    end_time: str = ""
    lookback_minutes: int | None = Field(default=None, ge=0, le=1440)
    alarm_code: str | None = None
    images: list[ImageUploadItem] = Field(default_factory=list, max_length=4)
    attachments: list[FileAttachmentItem] = Field(default_factory=list, max_length=5)


class FollowupTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(default_factory=lambda: uuid4().hex, min_length=6, max_length=80)
    message: str = Field(default="", max_length=4000)
    checked_step_ids: list[str] | None = None
    start_time: str = ""
    end_time: str = ""
    lookback_minutes: int | None = Field(default=None, ge=1, le=1440)
    images: list[ImageUploadItem] = Field(default_factory=list, max_length=4)
    attachments: list[FileAttachmentItem] = Field(default_factory=list, max_length=5)


class ScadaFrameIngestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=80)
    timestamp: str = Field(min_length=1, max_length=64)
    flow_rate: float = Field(ge=0.0, le=5000.0, allow_inf_nan=False)
    press_out: float = Field(ge=-0.2, le=20.0, allow_inf_nan=False)
    press_in: float = Field(ge=-0.2, le=5.0, allow_inf_nan=False)
    temp_de: float = Field(ge=-50.0, le=300.0, allow_inf_nan=False)
    temp_nde: float = Field(ge=-50.0, le=300.0, allow_inf_nan=False)
    vib_rms_de: float = Field(ge=0.0, le=200.0, allow_inf_nan=False)
    vib_rms_nde: float = Field(ge=0.0, le=200.0, allow_inf_nan=False)
    motor_current: float = Field(ge=0.0, le=5000.0, allow_inf_nan=False)
    operating_state: str = Field(default="", max_length=32)
    alarm_code: str = Field(default="", max_length=128)


class ScadaIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frames: list[ScadaFrameIngestItem] = Field(min_length=1, max_length=1000)


class StepToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completed_step_ids: list[str] = Field(default_factory=list)


class RotateKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_key: str = Field(default="", max_length=128)


class DeviceRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=80)
    display_name: str = Field(default="", max_length=120)
    location: str = Field(default="", max_length=160)
    rated_flow: float | None = Field(default=None, ge=0.0, le=5000.0, allow_inf_nan=False)
    rated_head: float | None = Field(default=None, ge=0.0, le=2000.0, allow_inf_nan=False)
    notes: str = Field(default="", max_length=500)
    operational_mode: str | None = Field(default=None, pattern="^(ACTIVE|MAINTENANCE|STANDBY)$")
    threshold_overrides: dict[str, float | None] | None = None
    source_db_url: str | None = Field(default=None, max_length=500)
    source_table: str | None = Field(default=None, max_length=64)
    sync_enabled: bool | None = None
    sync_interval_sec: int | None = Field(default=None, ge=2, le=3600)
    reset_cursor: bool = False


class DeviceModeUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operational_mode: str = Field(pattern="^(ACTIVE|MAINTENANCE|STANDBY)$")


class DeviceDbProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_db_url: str = Field(min_length=1, max_length=500)
    source_table: str = Field(default="scada_telemetry", max_length=64)
    device_id: str = Field(default="", max_length=80)


class WorkOrderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=80)
    work_type: str = Field(default="CORRECTIVE", pattern="^(CORRECTIVE|PREVENTIVE|INSPECTION)$")
    status: str = Field(default="COMPLETED", pattern="^(IN_PROGRESS|COMPLETED)$")
    fault_summary: str = Field(min_length=1, max_length=1000)
    actions_taken: str = Field(default="", max_length=2000)
    engineer: str = Field(min_length=1, max_length=80)
    incident_id: str = Field(default="", max_length=80)
    archive_trace_id: str = Field(default="", max_length=100)
    parts_used: str = Field(default="", max_length=500)


class WorkOrderCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fault_summary: str = Field(default="", max_length=1000)
    actions_taken: str = Field(min_length=1, max_length=2000)
    parts_used: str = Field(default="", max_length=500)
    engineer: str = Field(default="", max_length=80)
    archive_trace_id: str = Field(default="", max_length=100)


class ManualIncidentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=80)
    severity: str = Field(pattern="^(CRITICAL|WARNING)$")
    code: str = Field(default="", max_length=64)
    title: str = Field(min_length=1, max_length=160)
    detail: str = Field(default="", max_length=1000)
    reporter: str = Field(default="值班安全员", max_length=80)
    source: str = Field(default="MANUAL_SAFETY", pattern="^(MANUAL_SAFETY|SUPERVISORY_SYSTEM)$")
    external_ref: str = Field(default="", max_length=120)


class SupervisoryIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=80)
    severity: str = Field(pattern="^(CRITICAL|WARNING)$")
    code: str = Field(default="", max_length=64)
    title: str = Field(min_length=1, max_length=160)
    detail: str = Field(default="", max_length=1000)
    reporter: str = Field(default="外部监管系统", max_length=80)
    source: str = Field(default="SUPERVISORY_SYSTEM", pattern="^(MANUAL_SAFETY|SUPERVISORY_SYSTEM)$")
    external_ref: str = Field(default="", max_length=120)


class IncidentStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(OPEN|ACKNOWLEDGED|MAINTENANCE_HOLD|RESOLVED)$")
    actor: str = Field(default="控制台值班员", max_length=80)
    note: str = Field(default="", max_length=500)
    work_order_id: str = Field(default="", max_length=64)


class ScanSimulatorsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port_start: int = Field(default=8768, ge=1024, le=65535)
    port_end: int = Field(default=8778, ge=1024, le=65535)


class DataSourceSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(pattern="^(REAL|SIMULATOR)$")
    sim_port_start: int | None = Field(default=None, ge=1024, le=65535)
    sim_port_end: int | None = Field(default=None, ge=1024, le=65535)
    sim_url: str = Field(default="", max_length=200)


class RealDbProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    db_url: str = Field(min_length=1, max_length=500)
    table_name: str = Field(default="scada_telemetry", max_length=64)


class RealDbImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    db_url: str = Field(min_length=1, max_length=500)
    table_name: str = Field(default="scada_telemetry", max_length=64)
    device_ids: list[str] = Field(min_length=1, max_length=50)
    sync_interval_sec: int = Field(default=5, ge=2, le=3600)
    sync_enabled: bool = True


class RealHttpInterfaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    http_url: str = Field(default="", max_length=500)
    auth_header: str = Field(default="Authorization", max_length=80)
    auth_token: str = Field(default="", max_length=256)
    poll_sec: int = Field(default=5, ge=2, le=3600)
    enabled: bool = False
    test_now: bool = True


class DisplaySettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_window_minutes: int = Field(ge=1, le=1440)


class LlmProviderSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1, max_length=40)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    model: str | None = Field(default=None, max_length=120)
    vision_model: str | None = Field(default=None, max_length=120)
    activate: bool = False


class LlmProviderTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1, max_length=40)
    base_url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=512)
    model: str = Field(default="", max_length=120)


class SimulatorActionProxyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "set_speed",
        "step_frames",
        "set_pump_fault",
        "apply_scenario",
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
    template_id: str = Field(default="", max_length=80)
    incident_id: str = Field(default="", max_length=80)
    seed_hours: int = Field(default=12, ge=1, le=48)


def _decode_uploaded_images(
    images: list[ImageUploadItem],
    uploads_dir: Path,
    prefix: str,
    *,
    start_idx: int = 0,
) -> list[ImageRef]:
    refs: list[ImageRef] = []
    for offset, item in enumerate(images):
        idx = start_idx + offset
        header, _, b64 = item.data_url.partition(",")
        raw_b64 = b64 if b64 else header
        try:
            data = base64.b64decode(raw_b64, validate=True)
            from PIL import Image, ImageOps

            img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
            img.thumbnail((1280, 1280))
            img_path = uploads_dir / f"{prefix}-{idx}.jpg"
            img.save(img_path, "JPEG", quality=85)
            refs.append(ImageRef(image_id=f"img-{idx + 1}", uri=str(img_path.resolve()), source="lan-ui"))
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"图片解析失败：{item.name}") from exc
    return refs


def _save_uploaded_attachments(
    attachments: list[FileAttachmentItem],
    uploads_dir: Path,
    prefix: str,
) -> tuple[list[dict[str, Any]], str]:
    """保存文本/日志/CSV 附件副本，并构造供智能助理审阅的上下文摘要。"""
    if not attachments:
        return [], ""
    saved: list[dict[str, Any]] = []
    blocks: list[str] = []
    for idx, item in enumerate(attachments):
        raw_name = item.name.strip() or f"attachment-{idx + 1}.txt"
        safe_name = re.sub(r"[^A-Za-z0-9._\u4e00-\u9fff-]+", "_", raw_name)[:80] or f"file-{idx + 1}.txt"
        out_path = uploads_dir / f"{prefix}-f{idx + 1}-{safe_name}"
        text = (item.content_text or "").replace("\r\n", "\n").strip()
        if text:
            out_path.write_text(text, encoding="utf-8")
        size_val = int(item.size_bytes or len(text.encode("utf-8")))
        saved.append(
            {
                "name": raw_name,
                "mime_type": item.mime_type or "text/plain",
                "size_bytes": size_val,
                "path": str(out_path) if text else "",
            }
        )
        excerpt = text[:4000] + ("\n…（内容已截断）" if len(text) > 4000 else "")
        if excerpt:
            blocks.append(f"[附件 {raw_name} ({size_val} B)]\n{excerpt}")
        else:
            blocks.append(f"[附件 {raw_name} ({item.mime_type}, {size_val} B)]")
    return saved, ("\n\n" + "\n\n".join(blocks)) if blocks else ""


def _summarize_state(state: DiagnosisState, *, job_status: str = "COMPLETED", error: str = "") -> dict[str, Any]:
    alert = state.alert
    session = state.session
    first_input = session.turns[0].engineer_input.strip() if session.turns else ""
    latest_input = session.turns[-1].engineer_input.strip() if session.turns else ""
    raw_query = (first_input or state.context.user_query or latest_input).strip()
    headline = raw_query[:42] + ("…" if len(raw_query) > 42 else "") if raw_query else state.context.device_id
    steps_total = len(session.repair_steps)
    steps_done = sum(1 for step in session.repair_steps if step.completed)
    logic_nodes_count = sum(len(turn.logic_chain) for turn in session.turns)
    if state.reasoning.failure_mode:
        failure_mode = state.reasoning.failure_mode.value
    elif state.manual.status == "HIT" and state.data.quality.status in ("EMPTY", "FAILED"):
        failure_mode = "QA_DIRECT"
    elif state.reasoning.proposal is None and state.manual.status in ("NO_HIT", "FAILED"):
        failure_mode = "INSUFFICIENT_EVIDENCE"
    else:
        failure_mode = "UNKNOWN"
    return {
        "trace_id": state.context.trace_id,
        "device_id": state.context.device_id,
        "headline": headline,
        "start_time": state.context.start_time,
        "end_time": state.context.end_time,
        "status": job_status,
        "turn_count": session.turn_count,
        "steps_done": steps_done,
        "steps_total": steps_total,
        "logic_nodes_count": logic_nodes_count,
        "alert_severity": alert.severity.value,
        "popup_required": alert.popup_required,
        "alert_id": alert.alert_id,
        "has_ai_conflict": alert.has_ai_conflict,
        "failure_mode": failure_mode,
        "archived_at": state.archive.archived_at or "",
        "total_points": state.data.quality.total_points,
        "evidence_count": len(state.manual.evidences),
        "error": error,
    }


def _parse_guide_chapters(guide_path: Path) -> list[dict]:
    if not guide_path.is_file():
        return []
    text = guide_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    chapters: list[dict] = []
    intro_lines: list[str] = []
    current: dict | None = None

    for line in lines:
        if line.startswith("# ") and not current and not chapters:
            continue
        if line.startswith("## "):
            if current is not None:
                chapters.append(current)
            title = line[3:].strip()
            current = {
                "index": len(chapters) + 1,
                "title": title,
                "short_title": title.split("：", 1)[0].split(" ", 1)[0],
                "lines": [],
                "sections": [],
            }
            if intro_lines and len(chapters) == 0:
                current["lines"].extend(intro_lines + [""])
                intro_lines = []
            continue
        if current is None:
            intro_lines.append(line)
        else:
            if line.startswith("### "):
                sec_title = line[4:].strip()
                sec_id = f"sec-{current['index']}-{len(current['sections']) + 1}"
                current["sections"].append({"id": sec_id, "title": sec_title})
            current["lines"].append(line)

    if current is not None:
        chapters.append(current)

    for ch in chapters:
        raw = "\n".join(ch["lines"]).strip()
        ch["raw"] = raw
        ch["hanzi_count"] = len(re.findall(r"[\u4e00-\u9fff]", raw))
        del ch["lines"]
    return chapters


def _markdown_to_blocks(raw: str, chapter_index: int) -> list[dict]:
    lines = raw.splitlines()
    blocks: list[dict] = []
    para: list[str] = []
    items: list[str] = []
    table: list[str] = []
    sec_counter = 0

    def flush_para():
        if para:
            blocks.append({"type": "p", "text": " ".join(s.strip() for s in para if s.strip())})
            para.clear()

    def flush_list():
        if items:
            blocks.append({"type": "ul", "items": list(items)})
            items.clear()

    def flush_table():
        if len(table) >= 2:
            headers = [c.strip() for c in table[0].strip().strip("|").split("|")]
            rows = []
            for rline in table[2:]:
                cells = [c.strip() for c in rline.strip().strip("|").split("|")]
                rows.append(cells)
            blocks.append({"type": "table", "headers": headers, "rows": rows})
        elif table:
            blocks.append({"type": "p", "text": " ".join(table)})
        table.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_para()
            flush_list()
            flush_table()
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            flush_para()
            flush_list()
            table.append(stripped)
            continue
        flush_table()

        if stripped.startswith("### "):
            flush_para()
            flush_list()
            sec_counter += 1
            blocks.append(
                {
                    "type": "h3",
                    "id": f"sec-{chapter_index}-{sec_counter}",
                    "text": stripped[4:].strip(),
                }
            )
        elif stripped.startswith("#### "):
            flush_para()
            flush_list()
            blocks.append({"type": "h4", "text": stripped[5:].strip()})
        elif re.match(r"^(?:[-*+]|\d+\.)\s+", stripped):
            flush_para()
            cleaned = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", stripped)
            items.append(cleaned)
        else:
            flush_list()
            para.append(stripped)

    flush_para()
    flush_list()
    flush_table()
    return blocks


def create_app(
    *,
    runtime_dir: Path | None = None,
    lan_key: str | None = None,
    lan_port: int = DEFAULT_LAN_PORT,
    discovery_port: int = DEFAULT_DISCOVERY_PORT,
    discovery_responder: Any = None,
    retention_days: int | None = None,
    warmup_runtime: bool | None = None,
) -> FastAPI:
    os.environ.setdefault("PHM_CHECKPOINT_DB", str(PROJECT_PATH / "data" / "checkpoints.db"))
    os.environ.setdefault("HF_HOME", str(PROJECT_PATH / ".venv" / "cache" / "huggingface"))
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    if (PROJECT_PATH / ".venv" / "cache" / "huggingface" / "hub").exists():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    eff_retention_days = (
        int(retention_days)
        if retention_days is not None
        else max(0, int(os.getenv("PHM_RETENTION_DAYS", "0") or "0"))
    )

    initial_key = (lan_key or "").strip() or load_or_create_lan_key(PROJECT_PATH)
    lan_runtime = {"key": initial_key}
    key_persist_dir = Path(runtime_dir) if runtime_dir is not None else (PROJECT_PATH / "data")
    llm_config_path = (
        Path(runtime_dir) / ".llm_providers.json"
        if runtime_dir is not None
        else resolve_llm_config_path()
    )

    job_root = Path(runtime_dir) if runtime_dir is not None else RUNTIME_DIR
    archives_dir = job_root / "archives"
    uploads_dir = job_root / "uploads"
    archives_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)

    ops_db_path = job_root / "ops.db"
    incident_store = IncidentStore(job_root / "incidents.db")
    sim_incident_store = IncidentStore(job_root / "sim_incidents.db")
    audit_store = AuditStore(ops_db_path)
    device_registry = DeviceRegistryStore(ops_db_path)
    work_order_store = WorkOrderStore(ops_db_path)
    mobile_tracker = MobileSessionTracker(db_path=ops_db_path)
    settings_store = SettingsStore(ops_db_path)

    started_at_dt = datetime.now(timezone.utc).replace(microsecond=0)
    started_monotonic = time_mod.monotonic()

    max_workers = max(1, int(os.getenv("PHM_DIAGNOSIS_WORKERS", "4") or "4"))
    executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="phm-ui")
    lock = RLock()
    live_jobs: dict[str, dict] = {}
    client_map: dict[str, str] = {}
    turn_client_map: dict[tuple[str, str], dict] = {}
    chapters_cache = _parse_guide_chapters(GUIDE_PATH)

    def _record_scada_latch_transitions(target_devices: list[str], actor: str) -> None:
        reg_configs = device_registry.list_registered()
        transitions = evaluate_and_latch_scada_incidents(
            incident_store,
            target_devices=target_devices,
            device_configs=reg_configs,
        )
        for inc_item, action in transitions:
            if action in ("CREATED", "ESCALATED", "AUTO_RESOLVED"):
                log_fn = logger.info if action == "AUTO_RESOLVED" else logger.warning
                log_fn(
                    "设备 %s SCADA 告警 [%s]：%s (id=%s)",
                    inc_item["device_id"],
                    action,
                    inc_item["title"],
                    inc_item["incident_id"],
                )
                audit_store.record(
                    level="INFO" if action == "AUTO_RESOLVED" else ("WARNING" if inc_item["severity"] == "WARNING" else "ERROR"),
                    category="INGEST",
                    actor=actor,
                    device_id=inc_item["device_id"],
                    action="SCADA_ALERT_TRANSITION",
                    summary=f"[{action}] {inc_item['title']}",
                    detail=f"id={inc_item['incident_id']} · {inc_item['detail']}",
                )

    db_sync_manager = DeviceDbSyncManager(
        device_registry=device_registry,
        audit_store=audit_store,
        on_frames_synced=lambda dev_id, _ts, _cnt: _record_scada_latch_transitions([dev_id], "db-sync"),
    )

    retention_stop = Event()
    retention_thread: Thread | None = None
    http_poll_thread: Thread | None = None
    do_warmup = (
        bool(warmup_runtime)
        if warmup_runtime is not None
        else (os.getenv("PYTEST_CURRENT_TEST") is None and os.getenv("PHM_DISABLE_WARMUP", "").strip() != "1")
    )

    def _warmup_runtime() -> None:
        t0 = time_mod.perf_counter()
        try:
            import src.utils.llm_client  # noqa: F401
            from src.orchestrator.graph import diagnosis_graph  # noqa: F401
            import src.sub_agents.vision_agent.vision_nodes  # noqa: F401
            import src.sub_agents.manual_agent.manual_agent  # noqa: F401
            from src.sub_agents.manual_agent.manual_llm import get_reviewer, get_rewriter
            from src.sub_agents.manual_agent.retriever import warm_up_retriever

            try:
                get_rewriter()
                get_reviewer()
            except Exception:
                pass
            warm = warm_up_retriever()
            elapsed = time_mod.perf_counter() - t0
            logger.info(
                "诊断引擎与检索模型预热完成（%.2fs, emb=%s, rerank=%s, ok=%s）",
                elapsed,
                warm.get("embedding_device"),
                warm.get("reranker_device"),
                warm.get("rerank_ok"),
            )
        except Exception as exc:
            logger.warning("后台预热异常（首次诊断将自动懒加载）：%s", exc)

    def _fetch_real_http_frames(http_url: str, auth_header: str = "Authorization", auth_token: str = "") -> list[dict[str, Any]]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if auth_token.strip():
            hdr_name = auth_header.strip() or "Authorization"
            headers[hdr_name] = auth_token.strip()
        req = urllib.request.Request(http_url.strip(), method="GET", headers=headers)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw) if raw else []
        if isinstance(payload, list):
            return [dict(item) for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict) and isinstance(payload.get("frames"), list):
            return [dict(item) for item in payload["frames"] if isinstance(item, dict)]
        raise ValueError("外部 HTTP 接口需返回 JSON 数组或包含 frames 数组的对象")

    def _http_poller_loop() -> None:
        while not retention_stop.is_set():
            cfg = settings_store.get_all()
            poll_sec = max(2, min(3600, int(cfg.get("real_http_poll_sec", "5") or "5")))
            if (
                cfg.get("data_source_mode", "REAL") == "REAL"
                and cfg.get("real_http_enabled") == "1"
                and cfg.get("real_http_url", "").strip()
            ):
                try:
                    frames = _fetch_real_http_frames(
                        cfg["real_http_url"],
                        cfg.get("real_http_auth_header", "Authorization"),
                        cfg.get("real_http_auth_token", ""),
                    )
                    if frames:
                        res = ingest_scada_frames(frames)
                        for dev_id, info in res.get("device_latest", {}).items():
                            device_registry.touch_ingest(dev_id, info["latest_ts"], info["count"])
                        _record_scada_latch_transitions(res.get("devices", []), "real-http-poll")
                except Exception as exc:
                    logger.warning("真实 HTTP 接口轮询异常：%s", exc)
            if retention_stop.wait(float(poll_sec)):
                break

    def _retention_loop() -> None:
        while not retention_stop.wait(3600.0):
            try:
                deleted = prune_telemetry_older_than(eff_retention_days)
                if deleted > 0:
                    logger.info("按留存策略（%d 天）清理超期遥测 %d 帧", eff_retention_days, deleted)
                    audit_store.record(
                        level="INFO",
                        category="SYSTEM",
                        actor="retention-worker",
                        action="PRUNE_TELEMETRY",
                        summary=f"清理早于 {eff_retention_days} 天的历史遥测 {deleted} 帧",
                    )
            except Exception as exc:
                logger.warning("数据留存清理失败：%s", exc)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        nonlocal retention_thread, http_poll_thread
        audit_store.record(
            level="INFO",
            category="SYSTEM",
            actor="server",
            action="SERVER_START",
            summary=f"CentriPump-PHM v{__version__} 生产服务启动（端口 {lan_port}）",
            detail=f"retention_days={eff_retention_days}, workers={max_workers}",
        )
        logger.info("CentriPump-PHM v%s 生产 API 就绪（HTTP:%d, UDP:%d）", __version__, lan_port, discovery_port)
        db_sync_manager.start()
        http_poll_thread = Thread(target=_http_poller_loop, name="phm-real-http-poll", daemon=True)
        http_poll_thread.start()
        if eff_retention_days > 0:
            retention_thread = Thread(target=_retention_loop, name="phm-retention", daemon=True)
            retention_thread.start()
        if do_warmup:
            Thread(target=_warmup_runtime, name="phm-runtime-warmup", daemon=True).start()
        try:
            yield
        finally:
            db_sync_manager.stop()
            retention_stop.set()
            if http_poll_thread is not None:
                http_poll_thread.join(timeout=1.5)
            if retention_thread is not None:
                retention_thread.join(timeout=1.5)
            audit_store.record(
                level="INFO",
                category="SYSTEM",
                actor="server",
                action="SERVER_STOP",
                summary=f"CentriPump-PHM v{__version__} 生产服务停止",
            )
            executor.shutdown(wait=False)

    app = FastAPI(title="CentriPump-PHM LAN Production API", version=__version__, lifespan=_lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^(https?://(localhost|127\.0\.0\.1|appassets\.androidplatform\.net|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[0-1])\.\d+\.\d+)(:\d+)?|capacitor://localhost|file://)$",
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-PHM-Key", "X-PHM-Device", "X-PHM-Console", "Authorization"],
    )

    @app.middleware("http")
    async def _request_guard_and_log(request: Request, call_next):
        t0 = time_mod.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            elapsed_ms = (time_mod.perf_counter() - t0) * 1000.0
            logger.exception("未捕获请求异常 %s %s (%.1f ms): %s", request.method, request.url.path, elapsed_ms, exc)
            raise

        elapsed_ms = (time_mod.perf_counter() - t0) * 1000.0
        path = request.url.path
        if request.method == "POST" or response.status_code >= 400:
            log_fn = logger.warning if response.status_code >= 400 else logger.info
            log_fn(
                "%s %s -> %d (%.1f ms) client=%s",
                request.method,
                path,
                response.status_code,
                elapsed_ms,
                request.client.host if request.client else "-",
            )

        if request.headers.get("access-control-request-private-network", "").lower() == "true":
            response.headers["Access-Control-Allow-Private-Network"] = "true"
        if path in ("/", "/app.js", "/styles.css", "/themes.js", "/tokens.css", "/vendor/jsqr.js", "/console", "/console/") or path.startswith("/console/"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    def _client_ip(request: Request) -> str:
        return request.client.host if request.client else ""

    def _is_loopback_host(host: str) -> bool:
        return host in ("127.0.0.1", "::1", "localhost", "testclient")

    def _require_local_console(request: Request) -> None:
        if not _is_loopback_host(_client_ip(request)):
            raise HTTPException(status_code=403, detail="控制台仅限服务端本机访问")

    def _require_lan_auth(request: Request) -> None:
        current_key = lan_runtime["key"]
        header_key = request.headers.get("X-PHM-Key", "").strip()
        if not header_key:
            auth_header = request.headers.get("Authorization", "").strip()
            if auth_header.lower().startswith("bearer "):
                header_key = auth_header[7:].strip()
        authorized = bool(header_key and verify_lan_key(header_key, current_key))
        if not authorized:
            cookie_token = request.cookies.get(SESSION_COOKIE_NAME, "")
            authorized = bool(cookie_token and verify_session_token(cookie_token, current_key))
        if not authorized:
            raise HTTPException(status_code=401, detail="需要有效的局域网访问密钥")

        ip = _client_ip(request)
        ua = request.headers.get("User-Agent", "")
        device_id = request.headers.get("X-PHM-Device", "").strip()
        if not mobile_tracker.record_access(ip, ua, device_id):
            raise HTTPException(status_code=401, detail="当前终端连接已被控制台强制下线，请重新验证密钥")

    def _require_lan_or_local(request: Request) -> None:
        if _is_loopback_host(_client_ip(request)) and request.headers.get("X-PHM-Console", "") == "1":
            return
        _require_lan_auth(request)

    def _prune_live_jobs() -> None:
        if len(live_jobs) <= MAX_LIVE_JOB_CACHE:
            return
        removable = [
            (tid, job.get("finished_at", 0.0))
            for tid, job in live_jobs.items()
            if job["status"] in ("COMPLETED", "FAILED")
        ]
        removable.sort(key=lambda item: item[1])
        overflow = len(live_jobs) - MAX_LIVE_JOB_CACHE
        for tid, _ in removable[:overflow]:
            live_jobs.pop(tid, None)

    def _read_built_apk_meta() -> dict[str, Any]:
        apk_path = PROJECT_PATH / "android" / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
        if not apk_path.is_file():
            return {"ready": False, "version": __version__, "version_code": 0, "mtime": 0, "path": apk_path}
        apk_ver = __version__
        apk_code = 0
        meta_path = apk_path.with_name("output-metadata.json")
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                elem = (meta.get("elements") or [{}])[0]
                if elem.get("versionName"):
                    apk_ver = str(elem["versionName"]).strip()
                if elem.get("versionCode") is not None:
                    apk_code = int(elem["versionCode"])
            except Exception:
                pass
        try:
            apk_mtime = int(apk_path.stat().st_mtime)
        except OSError:
            apk_mtime = 0
        return {
            "ready": True,
            "version": apk_ver,
            "version_code": apk_code,
            "mtime": apk_mtime,
            "path": apk_path,
        }

    def _build_connection_snapshot() -> dict[str, Any]:
        import urllib.parse

        lan_ip = detect_lan_ip()
        lan_url = f"http://{lan_ip}:{lan_port}"
        current_key = lan_runtime["key"]
        pair_url = f"{lan_url}/#k={urllib.parse.quote(current_key, safe='')}"
        apk_meta = _read_built_apk_meta()
        apk_ver = apk_meta["version"]
        apk_code = apk_meta["version_code"]
        if apk_meta["ready"]:
            apk_url = (
                f"{lan_url}/api/lan/apk?v={urllib.parse.quote(apk_ver, safe='')}"
                f"&b={apk_code}&t={apk_meta['mtime']}"
            )
        else:
            apk_url = f"{lan_url}/api/lan/apk?v={urllib.parse.quote(__version__, safe='')}"
        return {
            "lan_url": lan_url,
            "lan_key": current_key,
            "discovery_port": discovery_port,
            "pair_url": pair_url,
            "apk_ready": apk_meta["ready"],
            "apk_version": apk_ver,
            "apk_version_code": apk_code,
            "apk_up_to_date": bool(apk_meta["ready"] and apk_ver == __version__),
            "apk_url": apk_url,
            "pair_qr_svg": render_qr_svg(pair_url, label="免输密钥配对二维码"),
            "apk_qr_svg": render_qr_svg(apk_url, label=f"安卓 APK v{apk_ver}"),
        }

    def _merged_devices() -> list[dict[str, Any]]:
        scada_devs = list_scada_devices(csv_fallback="")
        reg_map = device_registry.list_registered()
        now_utc = datetime.now(timezone.utc)
        by_id: dict[str, dict[str, Any]] = {}

        def _sync_fields(reg: dict[str, Any]) -> dict[str, Any]:
            th_ov = reg.get("threshold_overrides") or {}
            return {
                "operational_mode": reg.get("operational_mode") or "ACTIVE",
                "threshold_overrides": th_ov,
                "effective_thresholds": effective_thresholds(th_ov),
                "source_db_url": reg.get("source_db_url") or "",
                "source_table": reg.get("source_table") or "scada_telemetry",
                "sync_enabled": bool(reg.get("sync_enabled", False)),
                "sync_interval_sec": int(reg.get("sync_interval_sec") or 5),
                "sync_cursor_ts": reg.get("sync_cursor_ts") or "",
                "last_sync_at": reg.get("last_sync_at") or "",
                "last_sync_status": reg.get("last_sync_status") or "IDLE",
                "last_sync_error": reg.get("last_sync_error") or "",
            }

        for dev in scada_devs:
            did = dev["device_id"]
            reg = reg_map.get(did, {})
            freshness, age_sec = classify_freshness(reg.get("last_ingested_at", ""), now_utc=now_utc)
            by_id[did] = {
                **dev,
                "display_name": reg.get("display_name") or did,
                "location": reg.get("location") or "",
                "rated_flow": reg.get("rated_flow"),
                "rated_head": reg.get("rated_head"),
                "notes": reg.get("notes") or "",
                "last_ingested_at": reg.get("last_ingested_at") or "",
                "ingested_frames": int(reg.get("ingested_frames") or 0),
                "freshness": freshness,
                "age_seconds": age_sec,
                "source_domain": "REAL",
                "channels": build_default_channel_schemas(reg.get("threshold_overrides")),
                **_sync_fields(reg),
            }

        for did, reg in reg_map.items():
            if did in by_id:
                continue
            freshness, age_sec = classify_freshness(reg.get("last_ingested_at", ""), now_utc=now_utc)
            by_id[did] = {
                "device_id": did,
                "point_count": 0,
                "min_time": "",
                "max_time": "",
                "latest_state": "NO_DATA",
                "latest_alarm": "NONE",
                "latest_point": None,
                "source": "registry",
                "display_name": reg.get("display_name") or did,
                "location": reg.get("location") or "",
                "rated_flow": reg.get("rated_flow"),
                "rated_head": reg.get("rated_head"),
                "notes": reg.get("notes") or "",
                "last_ingested_at": reg.get("last_ingested_at") or "",
                "ingested_frames": int(reg.get("ingested_frames") or 0),
                "freshness": freshness,
                "age_seconds": age_sec,
                "source_domain": "REAL",
                "channels": build_default_channel_schemas(reg.get("threshold_overrides")),
                **_sync_fields(reg),
            }

        return [by_id[k] for k in sorted(by_id.keys())]

    def _active_sim_url() -> str:
        raw = settings_store.get_all()
        if raw.get("data_source_mode") == "SIMULATOR":
            return raw.get("sim_url", "").strip().rstrip("/")
        return ""

    def _sim_http_get(sim_url: str, path_and_query: str) -> Any:
        with urllib.request.urlopen(f"{sim_url.rstrip('/')}{path_and_query}", timeout=3.5) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None

    def _evaluate_sim_alerts(sim_devices: list[dict[str, Any]]) -> None:
        for dev in sim_devices:
            dev_id = str(dev.get("device_id") or "").strip()
            pt = dev.get("latest_point")
            if not dev_id or not pt:
                continue
            is_held = sim_incident_store.has_maintenance_hold(dev_id)
            has_scada = sim_incident_store.has_active_or_held_scada_incident(dev_id)
            wm = sim_incident_store.get_scada_watermark(dev_id)
            if wm and str(pt["ts"]) <= wm and not has_scada:
                continue
            rec = {
                "timestamp": pt["ts"],
                "flow_rate": pt["flow"],
                "press_out": pt["press_out"],
                "press_in": pt["press_in"],
                "temp_de": pt["temp_de"],
                "temp_nde": pt["temp_nde"],
                "vib_rms_de": pt["vib_de"],
                "vib_rms_nde": pt["vib_nde"],
                "motor_current": pt["current"],
                "operating_state": pt["state"],
                "alarm_code": pt.get("alarm", "NONE"),
            }
            detected = _evaluate_records_alert(dev_id, [rec])
            if detected is not None:
                if not is_held and (not wm or str(pt["ts"]) > wm):
                    sim_incident_store.upsert_scada_monitor_incident(**detected)
            elif pt["state"] == "NORMAL":
                sim_incident_store.resolve_open_scada_incident(
                    dev_id,
                    resolved_through_ts=str(pt["ts"]),
                    note="模拟设备实时监测已恢复稳态，系统自动消除",
                )

    def _active_devices() -> list[dict[str, Any]]:
        sim_url = _active_sim_url()
        if sim_url:
            try:
                devs = _sim_http_get(sim_url, "/api/sim/devices")
                if isinstance(devs, list):
                    return devs
            except Exception:
                return []
            return []
        return _merged_devices()

    def _collect_combined_alerts(*, include_resolved: bool = False) -> dict[str, Any]:
        sim_url = _active_sim_url()
        if sim_url:
            try:
                devices = _sim_http_get(sim_url, "/api/sim/devices")
                if not isinstance(devices, list):
                    devices = []
            except Exception:
                devices = []
            _evaluate_sim_alerts(devices)
            incidents = sim_incident_store.list_incidents(include_resolved=include_resolved)
            enriched = enrich_incidents_with_live_state(incidents, devices)
        else:
            reg_configs = device_registry.list_registered()
            evaluate_and_latch_scada_incidents(incident_store, device_configs=reg_configs)
            devices = _merged_devices()
            incidents = incident_store.list_incidents(include_resolved=include_resolved)
            enriched = enrich_incidents_with_live_state(incidents, devices)
        for item in enriched:
            item["available_actions"] = {
                "can_hold": item.get("status") != "RESOLVED",
                "can_unhold": item.get("status") == "MAINTENANCE_HOLD",
                "can_clear_by_wo": item.get("status") != "RESOLVED" and item.get("source") != "SCADA_MONITOR",
                "auto_clear_on_recover": item.get("source") == "SCADA_MONITOR",
            }
        active = [item for item in enriched if item["status"] not in ("RESOLVED", "MAINTENANCE_HOLD")]
        held_count = sum(1 for item in enriched if item["status"] == "MAINTENANCE_HOLD")
        critical_count = sum(1 for item in active if item["severity"] == "CRITICAL")
        warning_count = sum(1 for item in active if item["severity"] == "WARNING")
        return {
            "schema": build_ticket_schema(),
            "critical_count": critical_count,
            "warning_count": warning_count,
            "active_total": len(active),
            "held_count": held_count,
            "items": enriched,
        }

    def _kb_chunk_count() -> int:
        chroma_sqlite = PROJECT_PATH / "src" / "sub_agents" / "manual_agent" / "chroma_db" / "chroma.sqlite3"
        if not chroma_sqlite.is_file():
            return 0
        import sqlite3

        with sqlite3.connect(chroma_sqlite) as conn:
            try:
                return int(conn.execute("SELECT count(*) FROM embeddings").fetchone()[0])
            except Exception:
                return 0

    def _build_health_snapshot() -> dict[str, Any]:
        devices = _merged_devices()
        alerts = _collect_combined_alerts(include_resolved=False)
        sessions = mobile_tracker.list_sessions()
        active_sessions = sum(1 for s in sessions if s["status"] == "ACTIVE")
        live_count = count_live_telemetry()
        sync_enabled_cnt = sum(1 for d in devices if d.get("sync_enabled"))
        wo_cnt = len(work_order_store.list_work_orders(limit=500))
        default_dev = devices[0]["device_id"] if devices else ""
        raw_cfg = settings_store.get_all()
        llm_pub = get_public_llm_settings(config_path=llm_config_path)
        return {
            "status": "ok",
            "version": __version__,
            "started_at": started_at_dt.isoformat(),
            "uptime_sec": int(max(0.0, time_mod.monotonic() - started_monotonic)),
            "lan_url": f"http://{detect_lan_ip()}:{lan_port}",
            "default_device": default_dev,
            "device_count": len(devices),
            "sync_enabled_devices": sync_enabled_cnt,
            "work_orders_count": wo_cnt,
            "scada_points": live_count,
            "live_scada_points": live_count,
            "active_alerts": {
                "critical_count": alerts["critical_count"],
                "warning_count": alerts["warning_count"],
                "active_total": alerts["active_total"],
            },
            "active_mobile_sessions": active_sessions,
            "kb_chunks": _kb_chunk_count(),
            "guide_chapters": len(chapters_cache),
            "llm_provider": llm_pub["active_provider"],
            "llm_provider_label": llm_pub["active_label"],
            "llm_base_url": llm_pub["active_base_url"],
            "llm_model": llm_pub["active_model"] or os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
            "llm_vision_model": llm_pub["active_vision_model"],
            "llm_configured": llm_pub["active_configured"],
            "deepseek_configured": llm_pub["active_configured"],
            "retention_days": eff_retention_days,
            "data_source_mode": raw_cfg.get("data_source_mode", "REAL") or "REAL",
            "default_window_minutes": int(raw_cfg.get("default_window_minutes", "15") or "15"),
        }

    def _resolve_submission_window(
        device_id: str,
        start_time: str,
        end_time: str,
        lookback_minutes: int | None,
    ) -> tuple[str, str]:
        if not device_id.strip() or device_id.strip() == "GENERAL-QA":
            return "", ""
        if lookback_minutes is None:
            return start_time.strip(), end_time.strip()
        if lookback_minutes <= 0:
            return "", ""
        devices = _active_devices()
        dev_meta = next((d for d in devices if d["device_id"] == device_id.strip()), None)
        if dev_meta is not None and dev_meta.get("min_time") and dev_meta.get("max_time"):
            min_dt = datetime.fromisoformat(dev_meta["min_time"])
            max_dt = datetime.fromisoformat(dev_meta["max_time"])
        else:
            today = datetime.now(timezone.utc).date()
            min_dt = datetime.combine(today, datetime.min.time())
            max_dt = datetime.combine(today, datetime.max.time().replace(microsecond=0))
        try:
            start_dt, end_dt, _ = resolve_end_and_lookback(
                min_dt,
                max_dt,
                end_time=end_time,
                lookback_minutes=lookback_minutes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return start_dt.isoformat(), end_dt.isoformat()

    def _load_archived_sessions() -> dict[str, DiagnosisState]:
        archived: dict[str, DiagnosisState] = {}
        if not archives_dir.is_dir():
            return archived
        for json_file in sorted(archives_dir.glob("*.json")):
            try:
                state = DiagnosisState.model_validate_json(json_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            archived[state.context.trace_id] = state
        return archived

    def _list_archive_summaries() -> list[dict[str, Any]]:
        archived = _load_archived_sessions()
        items: dict[str, dict[str, Any]] = {}
        for tid, state in archived.items():
            items[tid] = _summarize_state(state, job_status="COMPLETED")
        with lock:
            for tid, job in live_jobs.items():
                if job.get("ephemeral_failed"):
                    continue
                if tid in items and job["status"] == "FAILED":
                    continue
                if job["status"] != "COMPLETED" or tid not in items:
                    items[tid] = _summarize_state(job["state"], job_status=job["status"], error=job.get("error", ""))
        return sorted(
            items.values(),
            key=lambda x: (x["status"] == "RUNNING", x["archived_at"] or x["start_time"], x["trace_id"]),
            reverse=True,
        )

    def _resolve_archive(trace_id: str) -> tuple[DiagnosisState, str, str]:
        with lock:
            live = live_jobs.get(trace_id)
        archived = _load_archived_sessions()

        if live and live["status"] != "COMPLETED":
            return live["state"], live["status"], live.get("error", "")
        if trace_id in archived:
            return archived[trace_id], "COMPLETED", ""
        if live:
            return live["state"], live["status"], live.get("error", "")
        raise HTTPException(status_code=404, detail="未找到指定诊断存档")

    def _build_archive_detail(
        trace_id: str,
        state: DiagnosisState,
        status: str,
        error: str,
    ) -> dict[str, Any]:
        from src.utils.execution_store import execution_history

        try:
            stages = execution_history(trace_id)
        except Exception:
            stages = []

        with lock:
            live = live_jobs.get(trace_id)
            live_steps = _public_process_steps(live["process_steps"]) if (live and live.get("process_steps")) else None
            pending_turn = dict(live["pending_turn"]) if (live and status == "RUNNING" and live.get("pending_turn")) else None
            extra_refs = list(live.get("pending_image_refs") or []) if (live and status == "RUNNING") else []
            elapsed_ms = (
                int(max(0.0, (live.get("finished_at") or time_mod.monotonic()) - live["started_mono"]) * 1000)
                if (live and live.get("started_mono"))
                else 0
            )

        all_refs = list(state.context.image_refs or [])
        seen_img_ids = {r.image_id for r in all_refs}
        for r in extra_refs:
            if r.image_id not in seen_img_ids:
                all_refs.append(r)
                seen_img_ids.add(r.image_id)

        images = [
            {
                "image_id": ref.image_id,
                "name": Path(ref.uri).name if ref.uri else f"{ref.image_id}.jpg",
                "url": f"/api/archives/{trace_id}/images/{ref.image_id}",
            }
            for ref in all_refs
        ]

        if live_steps is not None:
            process_steps = live_steps
        elif status == "COMPLETED":
            process_steps = _synthesize_completed_steps(state, stages)
        else:
            process_steps = _public_process_steps(_build_initial_process_steps(state))

        summary = _summarize_state(state, job_status=status, error=error)
        if elapsed_ms > 0:
            summary["elapsed_ms"] = elapsed_ms

        return {
            "summary": summary,
            "state": state.model_dump(mode="json"),
            "stages": stages,
            "images": images,
            "process_steps": process_steps,
            "pending_turn": pending_turn,
        }

    def _init_live_tracker(
        trace_id: str,
        state: DiagnosisState,
        *,
        pending_turn: dict[str, Any] | None = None,
        pending_image_refs: list[ImageRef] | None = None,
    ) -> dict[str, Any]:
        has_new_imgs = bool(pending_image_refs)
        steps = _build_initial_process_steps(state, has_new_images=has_new_imgs)
        job = {
            "state": state,
            "status": "RUNNING",
            "error": "",
            "started_mono": time_mod.monotonic(),
            "process_steps": steps,
            "step_map": {s["node"]: s for s in steps},
            "events": [
                {
                    "id": 1,
                    "event": "stage",
                    "data": {
                        "node": "start_node",
                        "steps": _public_process_steps(steps),
                        "elapsed_ms": 0,
                        "reply_ready": False,
                    },
                }
            ],
            "next_event_id": 2,
            "stream_reply_text": "",
            "pending_turn": pending_turn,
            "pending_image_refs": list(pending_image_refs or []),
        }
        live_jobs[trace_id] = job
        return job

    def _on_graph_node_update(trace_id: str, node_name: str, node_out: Any) -> None:
        now_mono = time_mod.monotonic()
        with lock:
            job = live_jobs.get(trace_id)
            if not job or "step_map" not in job:
                return
            step_map = job["step_map"]
            if node_name in step_map:
                entry = step_map[node_name]
                st, detail, reply_text = _summarize_node_outcome(node_name, node_out, state_hint=job.get("state"))
                started = entry.get("_started_mono") or job.get("started_mono") or now_mono
                entry["status"] = st
                entry["detail"] = detail
                entry["elapsed_ms"] = max(1, int((now_mono - started) * 1000)) if st != "skipped" else 0
                if reply_text:
                    job["stream_reply_text"] = reply_text

            urgent_alert_payload: dict[str, Any] | None = None
            if node_name == "safety_notice":
                if step_map.get("data", {}).get("status") == "skipped" and node_name in step_map:
                    step_map[node_name]["status"] = "skipped"
                    step_map[node_name]["detail"] = "无时序"
                    step_map[node_name]["elapsed_ms"] = 0
                else:
                    al_plain = _to_plain(_to_plain(node_out).get("alert"))
                    if al_plain.get("popup_required") and al_plain.get("severity") == "DANGER":
                        urgent_alert_payload = al_plain

            if node_name in ("engineer_text", "data", "safety_notice", "vision"):
                if node_name == "data" and "safety_notice" in step_map:
                    sn_entry = step_map["safety_notice"]
                    if step_map["data"]["status"] == "skipped":
                        sn_entry["status"] = "skipped"
                        sn_entry["detail"] = "无时序"
                        sn_entry["elapsed_ms"] = 0
                    elif sn_entry["status"] == "pending":
                        sn_entry["status"] = "running"
                        sn_entry["_started_mono"] = now_mono
                parallel_done = all(
                    step_map[n]["status"] in ("done", "skipped")
                    for n in ("engineer_text", "data", "safety_notice", "vision")
                )
                if parallel_done and step_map["evidence_merge"]["status"] == "pending":
                    step_map["evidence_merge"]["status"] = "running"
                    step_map["evidence_merge"]["_started_mono"] = now_mono
            elif node_name == "manual":
                has_scada = (
                    step_map["data"]["status"] == "done"
                    and "异常" not in str(step_map["data"].get("detail") or "")
                )
                has_defect = "缺陷" in str(step_map["vision"].get("detail") or "")
                if has_scada or has_defect:
                    nxt = "reasoner"
                else:
                    r_entry = step_map.get("reasoner")
                    if r_entry and r_entry["status"] in ("pending", "running"):
                        r_entry["status"] = "skipped"
                        r_entry["detail"] = "短链跳过"
                        r_entry["elapsed_ms"] = 0
                    nxt = "assistant_reply"
                if nxt in step_map and step_map[nxt]["status"] == "pending":
                    step_map[nxt]["status"] = "running"
                    step_map[nxt]["_started_mono"] = now_mono
            elif node_name in _NEXT_SEQUENTIAL_STAGE:
                if node_name == "assistant_reply":
                    r_entry = step_map.get("reasoner")
                    if r_entry and r_entry["status"] in ("pending", "running"):
                        r_entry["status"] = "skipped"
                        r_entry["detail"] = "短链跳过"
                        r_entry["elapsed_ms"] = 0
                nxt = _NEXT_SEQUENTIAL_STAGE[node_name]
                if nxt in step_map and step_map[nxt]["status"] == "pending":
                    step_map[nxt]["status"] = "running"
                    step_map[nxt]["_started_mono"] = now_mono

            eid = job["next_event_id"]
            job["next_event_id"] = eid + 1
            stage_data: dict[str, Any] = {
                "node": node_name,
                "steps": _public_process_steps(job["process_steps"]),
                "elapsed_ms": int(max(0.0, now_mono - job["started_mono"]) * 1000),
                "reply_ready": bool(job.get("stream_reply_text")),
            }
            if urgent_alert_payload is not None:
                stage_data["urgent_alert"] = urgent_alert_payload
            job["events"].append(
                {
                    "id": eid,
                    "event": "stage",
                    "data": stage_data,
                }
            )

    def _finalize_live_job(trace_id: str, final_state: DiagnosisState) -> None:
        now_mono = time_mod.monotonic()
        with lock:
            job = live_jobs.get(trace_id)
            if job and "process_steps" in job:
                for step in job["process_steps"]:
                    if step["status"] in ("pending", "running"):
                        st, detail, _ = _summarize_node_outcome(step["node"], {}, state_hint=final_state)
                        step["status"] = st
                        if detail:
                            step["detail"] = detail
                final_reply = final_state.session.turns[-1].assistant_reply if final_state.session.turns else ""
                if final_reply and not job.get("stream_reply_text"):
                    job["stream_reply_text"] = final_reply
                job["state"] = final_state
                job["status"] = "COMPLETED"
                job["error"] = ""
                job["finished_at"] = now_mono
                job["pending_turn"] = None
                job["pending_image_refs"] = []
                steps_snap = _public_process_steps(job["process_steps"])
                started_mono = job.get("started_mono") or now_mono
            else:
                steps_snap = None
                started_mono = now_mono
                live_jobs[trace_id] = {
                    "state": final_state,
                    "status": "COMPLETED",
                    "error": "",
                    "started_mono": started_mono,
                    "finished_at": now_mono,
                }
            _prune_live_jobs()

        detail_payload = _build_archive_detail(trace_id, final_state, "COMPLETED", "")
        if steps_snap is not None:
            detail_payload["process_steps"] = steps_snap
            detail_payload["summary"]["elapsed_ms"] = int(max(0.0, now_mono - started_mono) * 1000)

        with lock:
            job = live_jobs.get(trace_id)
            if job and "events" in job:
                eid = job["next_event_id"]
                job["next_event_id"] = eid + 1
                job["events"].append({"id": eid, "event": "done", "data": detail_payload})

    def _fail_live_job(
        trace_id: str,
        exc: Exception,
        *,
        is_new_session: bool = False,
        prev_state: DiagnosisState | None = None,
        client_id: str = "",
        cleanup_images: list[ImageRef] | None = None,
    ) -> None:
        now_mono = time_mod.monotonic()
        fatal = classify_fatal_error(exc)
        if fatal is not None:
            user_msg = fatal.user_message
            error_code = fatal.error_code
        else:
            user_msg = f"系统内部错误：{type(exc).__name__}"
            error_code = "SYSTEM_INTERNAL_ERROR"

        allowed_root = uploads_dir.resolve()
        for ref in cleanup_images or []:
            if not getattr(ref, "uri", ""):
                continue
            try:
                target = Path(ref.uri).resolve()
                if allowed_root in target.parents and target.is_file():
                    target.unlink()
            except OSError:
                pass

        with lock:
            if client_id:
                if is_new_session:
                    if client_map.get(client_id) == trace_id:
                        client_map.pop(client_id, None)
                else:
                    turn_client_map.pop((trace_id, client_id), None)

            job = live_jobs.get(trace_id)
            if job:
                for step in job.get("process_steps") or []:
                    if step.get("status") == "running":
                        step["status"] = "failed"
                        step["detail"] = "中止"
                if is_new_session:
                    job["ephemeral_failed"] = True
                elif prev_state is not None:
                    job["state"] = prev_state
                job["status"] = "FAILED"
                job["error"] = user_msg
                job["error_code"] = error_code
                job["finished_at"] = now_mono
                job["pending_turn"] = None
                job["pending_image_refs"] = []
                if "events" in job:
                    eid = job["next_event_id"]
                    job["next_event_id"] = eid + 1
                    job["events"].append(
                        {
                            "id": eid,
                            "event": "error",
                            "data": {
                                "error": user_msg,
                                "error_code": error_code,
                                "trace_id": trace_id,
                                "rolled_back": True,
                            },
                        }
                    )
            _prune_live_jobs()

    def _persist_archive_update(trace_id: str, updated_state: DiagnosisState) -> dict[str, Any]:
        from src.orchestrator.runner import write_state_archive

        write_state_archive(updated_state, archives_dir / f"{trace_id}.json")
        with lock:
            live_jobs[trace_id] = {
                "state": updated_state,
                "status": "COMPLETED",
                "error": "",
                "finished_at": time_mod.monotonic(),
            }
            _prune_live_jobs()
        return _build_archive_detail(trace_id, updated_state, "COMPLETED", "")

    def _empty_series_payload(target_device: str, lookback_minutes: int | None) -> dict[str, Any]:
        reg = device_registry.list_registered().get(target_device, {})
        freshness, age_sec = classify_freshness(reg.get("last_ingested_at", ""))
        return {
            "device_id": target_device,
            "mode": "live",
            "start_time": "",
            "end_time": "",
            "lookback_minutes": lookback_minutes or 30,
            "span_minutes": lookback_minutes or 30,
            "is_live": True,
            "device_bounds": {"min_time": "", "max_time": "", "total_points": 0},
            "timeline_anomalies": [],
            "raw_points": 0,
            "latest_point": None,
            "summary": {},
            "rule_hits": [],
            "thresholds": effective_thresholds(reg.get("threshold_overrides")),
            "channels": build_default_channel_schemas(reg.get("threshold_overrides")),
            "series": [],
            "device_status": {
                "freshness": freshness,
                "age_seconds": age_sec,
                "operational_mode": reg.get("operational_mode") or "ACTIVE",
                "last_ingested_at": reg.get("last_ingested_at", ""),
                "ingested_frames": int(reg.get("ingested_frames") or 0),
                "display_name": reg.get("display_name") or target_device,
                "location": reg.get("location") or "",
            },
            "label": "暂未收到设备实时数据，等待数据库同步或网关推送",
        }

    # ---------------- 局域网发现、鉴权与健康探针 ----------------

    @app.get("/api/lan/ping")
    def lan_ping() -> dict[str, Any]:
        """仅供同网段客户端自动探测服务节点，不暴露任何业务数据。"""
        return {"service": "centripump-phm", "version": __version__}

    @app.get("/api/lan/apk")
    def download_android_apk() -> FileResponse:
        """供同局域网安卓真机免鉴权下载调试安装包，禁止浏览器缓存旧版本包。"""
        apk_meta = _read_built_apk_meta()
        apk_path = apk_meta["path"]
        if not apk_meta["ready"]:
            raise HTTPException(status_code=404, detail="尚未编译生成安卓安装包")
        ver = apk_meta["version"]
        code = apk_meta["version_code"]
        dl_name = f"centripump-phm-v{ver}-b{code}.apk" if code else f"centripump-phm-v{ver}.apk"
        return FileResponse(
            path=apk_path,
            media_type="application/vnd.android.package-archive",
            filename=dl_name,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
            },
        )

    @app.post("/api/lan/auth")
    def lan_auth(req: LanAuthRequest, request: Request, response: Response) -> dict[str, Any]:
        current_key = lan_runtime["key"]
        ip = _client_ip(request)
        ua = request.headers.get("User-Agent", "")
        device_hint = request.headers.get("X-PHM-Device", "").strip()
        if not verify_lan_key(req.key, current_key):
            audit_store.record(
                level="WARNING",
                category="AUTH",
                actor=ip or "unknown",
                device_id=device_hint,
                action="LAN_AUTH_FAILED",
                summary=f"局域网密钥校验失败（来源 {ip}）",
            )
            raise HTTPException(status_code=401, detail="访问密钥不正确")
        token = issue_session_token(current_key)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=30 * 24 * 3600,
        )
        session = mobile_tracker.record_auth(ip, ua, device_hint)
        audit_store.record(
            level="INFO",
            category="AUTH",
            actor=session["device_label"],
            device_id=device_hint,
            action="LAN_AUTH_OK",
            summary=f"终端 {session['device_label']} ({ip}) 鉴权接入成功",
        )
        return {
            "authenticated": True,
            "version": __version__,
            "lan_url": f"http://{detect_lan_ip()}:{lan_port}",
        }

    @app.post("/api/lan/logout")
    def lan_logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(SESSION_COOKIE_NAME)
        return {"authenticated": False}

    @app.get("/api/health", dependencies=[Depends(_require_lan_or_local)])
    def health() -> dict[str, Any]:
        return _build_health_snapshot()

    # ---------------- 手机端诊断存档与连续排障接口 ----------------

    @app.get("/api/archives", dependencies=[Depends(_require_lan_auth)])
    def list_archives() -> list[dict[str, Any]]:
        return _list_archive_summaries()

    @app.get("/api/archives/{trace_id}", dependencies=[Depends(_require_lan_auth)])
    def get_archive_detail(trace_id: str) -> dict[str, Any]:
        state, status, error = _resolve_archive(trace_id)
        return _build_archive_detail(trace_id, state, status, error)

    @app.get("/api/archives/{trace_id}/images/{image_id}", dependencies=[Depends(_require_lan_or_local)])
    def get_archive_image(trace_id: str, image_id: str) -> FileResponse:
        state, _status, _error = _resolve_archive(trace_id)
        with lock:
            live = live_jobs.get(trace_id)
            extra_refs = list(live.get("pending_image_refs") or []) if live else []
        candidates = list(state.context.image_refs or []) + extra_refs
        matched = next((ref for ref in candidates if ref.image_id == image_id.strip()), None)
        if matched is None or not matched.uri:
            raise HTTPException(status_code=404, detail="未找到指定图片")
        target = Path(matched.uri).resolve()
        allowed_root = uploads_dir.resolve()
        if allowed_root not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="图片文件不存在")
        return FileResponse(
            path=target,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @app.get("/api/archives/{trace_id}/stream", dependencies=[Depends(_require_lan_or_local)])
    async def stream_archive_events(
        trace_id: str,
        request: Request,
        max_events: int = Query(default=0, ge=0, le=500),
    ) -> StreamingResponse:
        """通过 SSE 实时推送诊断各中间阶段进度、助理流式回复文本与最终完整存档。"""
        state, status, error = _resolve_archive(trace_id)

        async def _sse_gen():
            cursor = 0
            streamed_chars = 0
            sent_events = 0
            idle_ticks = 0

            with lock:
                live = live_jobs.get(trace_id)
                is_live_tracked = bool(live and "events" in live)

            if not is_live_tracked:
                detail = await asyncio.to_thread(_build_archive_detail, trace_id, state, status, error)
                if detail.get("process_steps"):
                    stage_payload = json.dumps(
                        {
                            "node": "archiver",
                            "steps": detail["process_steps"],
                            "elapsed_ms": detail["summary"].get("elapsed_ms", 0),
                            "reply_ready": True,
                        },
                        ensure_ascii=False,
                    )
                    yield f"event: stage\ndata: {stage_payload}\n\n"
                if status == "COMPLETED":
                    turns = detail["state"].get("session", {}).get("turns") or []
                    reply_txt = str(turns[-1].get("assistant_reply") or "") if turns else ""
                    if reply_txt:
                        yield f"event: delta\ndata: {json.dumps({'chunk': reply_txt, 'accumulated': reply_txt}, ensure_ascii=False)}\n\n"
                    yield f"event: done\ndata: {json.dumps(detail, ensure_ascii=False)}\n\n"
                elif status == "FAILED":
                    with lock:
                        cur_job = live_jobs.get(trace_id)
                        err_code = str(cur_job.get("error_code") or "") if cur_job else ""
                        err_msg = str(cur_job.get("error") or error or "执行失败") if cur_job else (error or "执行失败")
                    yield f"event: error\ndata: {json.dumps({'error': err_msg, 'error_code': err_code, 'trace_id': trace_id, 'rolled_back': True}, ensure_ascii=False)}\n\n"
                return

            while True:
                if await request.is_disconnected():
                    break

                with lock:
                    job = live_jobs.get(trace_id)
                    if not job:
                        break
                    pending_ev = [ev for ev in job.get("events", []) if ev["id"] > cursor]
                    reply_target = str(job.get("stream_reply_text") or "")
                    cur_status = str(job.get("status") or "RUNNING")
                    cur_err = str(job.get("error") or error or "执行失败")
                    cur_err_code = str(job.get("error_code") or "")

                had_output = False
                for ev in pending_ev:
                    cursor = ev["id"]
                    if ev["event"] == "done":
                        if streamed_chars < len(reply_target):
                            tail = reply_target[streamed_chars:]
                            streamed_chars = len(reply_target)
                            yield f"event: delta\ndata: {json.dumps({'chunk': tail, 'accumulated': reply_target}, ensure_ascii=False)}\n\n"
                            sent_events += 1
                        yield f"event: done\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"
                        return
                    if ev["event"] == "error":
                        yield f"event: error\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"
                        return
                    yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"
                    sent_events += 1
                    had_output = True
                    if max_events > 0 and sent_events >= max_events:
                        return

                if reply_target and streamed_chars < len(reply_target):
                    step_size = 18 if cur_status == "COMPLETED" else 12
                    nxt_end = min(len(reply_target), streamed_chars + step_size)
                    chunk_txt = reply_target[streamed_chars:nxt_end]
                    streamed_chars = nxt_end
                    yield f"event: delta\ndata: {json.dumps({'chunk': chunk_txt, 'accumulated': reply_target[:nxt_end]}, ensure_ascii=False)}\n\n"
                    sent_events += 1
                    had_output = True
                    if max_events > 0 and sent_events >= max_events:
                        return
                    await asyncio.sleep(0.025)
                    continue

                if cur_status in ("COMPLETED", "FAILED") and not pending_ev:
                    if cur_status == "COMPLETED":
                        detail = await asyncio.to_thread(_build_archive_detail, trace_id, *(_resolve_archive(trace_id)))
                        yield f"event: done\ndata: {json.dumps(detail, ensure_ascii=False)}\n\n"
                    else:
                        yield f"event: error\ndata: {json.dumps({'error': cur_err, 'error_code': cur_err_code, 'trace_id': trace_id, 'rolled_back': True}, ensure_ascii=False)}\n\n"
                    return

                if not had_output:
                    idle_ticks += 1
                    if idle_ticks >= 200:
                        idle_ticks = 0
                        yield ": keepalive\n\n"
                else:
                    idle_ticks = 0
                await asyncio.sleep(0.06)

        return StreamingResponse(
            _sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/archives/{trace_id}/steps", dependencies=[Depends(_require_lan_auth)])
    def toggle_archive_steps(trace_id: str, req: StepToggleRequest) -> dict[str, Any]:
        from src.orchestrator.runner import sync_repair_steps

        state, status, _ = _resolve_archive(trace_id)
        if status == "RUNNING":
            raise HTTPException(status_code=409, detail="当前存档正在执行分析，请稍候再勾选步骤")
        updated = sync_repair_steps(state, req.completed_step_ids)
        return _persist_archive_update(trace_id, updated)

    @app.post("/api/archives/{trace_id}/turns", status_code=202, dependencies=[Depends(_require_lan_auth)])
    def submit_followup_turn(trace_id: str, req: FollowupTurnRequest) -> dict[str, Any]:
        msg = req.message.strip()
        raw_start = req.start_time.strip()
        raw_end = req.end_time.strip()
        has_window = bool(req.lookback_minutes is not None or (raw_start and raw_end))
        if not msg and not req.images and not req.attachments and not has_window:
            raise HTTPException(status_code=422, detail="追问内容、复测时间窗或现场文件至少须提供一项")

        with lock:
            if (trace_id, req.client_id) in turn_client_map:
                live = live_jobs.get(trace_id)
                if live:
                    return _summarize_state(live["state"], job_status=live["status"], error=live.get("error", ""))
                return dict(turn_client_map[(trace_id, req.client_id)])

            state, status, _ = _resolve_archive(trace_id)
            if status == "RUNNING":
                raise HTTPException(status_code=409, detail="该会话上一轮排障仍在进行中")

            if req.lookback_minutes is not None:
                new_start, new_end = _resolve_submission_window(
                    state.context.device_id,
                    raw_start,
                    raw_end,
                    req.lookback_minutes,
                )
            else:
                new_start, new_end = raw_start, raw_end

            start_idx = len(state.context.image_refs or [])
            turn_prefix = f"{trace_id}-t{state.session.turn_count + 1}"
            new_image_refs = _decode_uploaded_images(req.images, uploads_dir, turn_prefix, start_idx=start_idx)
            _, attach_suffix = _save_uploaded_attachments(req.attachments, uploads_dir, turn_prefix)
            effective_msg = (msg + attach_suffix).strip() if attach_suffix else msg

            running_summary = _summarize_state(state, job_status="RUNNING")
            _init_live_tracker(
                trace_id,
                state,
                pending_turn={
                    "message": effective_msg,
                    "image_ids": [ref.image_id for ref in new_image_refs],
                },
                pending_image_refs=new_image_refs,
            )
            turn_client_map[(trace_id, req.client_id)] = running_summary

        def _followup_worker():
            from src.orchestrator.runner import run_followup

            archive_file = archives_dir / f"{trace_id}.json"
            with log_context(trace_id=trace_id, thread_id=trace_id, graph_name="diagnosis"):
                try:
                    updated_state = run_followup(
                        state,
                        user_message=effective_msg,
                        checked_step_ids=req.checked_step_ids,
                        start_time=new_start,
                        end_time=new_end,
                        new_image_refs=new_image_refs,
                        archive_path=str(archive_file),
                        on_node_update=lambda node_name, node_out: _on_graph_node_update(trace_id, node_name, node_out),
                    )
                    _finalize_live_job(trace_id, updated_state)
                    audit_store.record(
                        level="INFO",
                        category="DIAGNOSIS",
                        actor="orchestrator",
                        device_id=updated_state.context.device_id,
                        action="FOLLOWUP_COMPLETED",
                        summary=f"存档 {trace_id} 第 {updated_state.session.turn_count} 轮追问完成",
                    )
                except Exception as exc:
                    logger.exception("连续排障追问失败 trace=%s", trace_id)
                    _fail_live_job(
                        trace_id,
                        exc,
                        is_new_session=False,
                        prev_state=state,
                        client_id=req.client_id,
                        cleanup_images=new_image_refs,
                    )
                    audit_store.record(
                        level="ERROR",
                        category="DIAGNOSIS",
                        actor="orchestrator",
                        device_id=state.context.device_id,
                        action="FOLLOWUP_FAILED",
                        summary=f"存档 {trace_id} 追问执行失败",
                        detail=f"{type(exc).__name__}: {exc}",
                    )

        executor.submit(_followup_worker)
        return running_summary

    @app.post("/api/diagnose", status_code=202, dependencies=[Depends(_require_lan_auth)])
    def submit_diagnosis(req: DiagnoseSubmitRequest) -> dict[str, Any]:
        with lock:
            if req.client_id in client_map:
                existing_id = client_map[req.client_id]
                job = live_jobs[existing_id]
                return _summarize_state(job["state"], job_status=job["status"], error=job.get("error", ""))

        target_device = req.device_id.strip() or "GENERAL-QA"
        raw_query = req.user_query.strip()
        if not raw_query and not req.images and not req.attachments:
            raise HTTPException(status_code=422, detail="提问内容或现场文件至少须提供一项")

        resolved_start, resolved_end = _resolve_submission_window(
            target_device,
            req.start_time,
            req.end_time,
            req.lookback_minutes,
        )
        trace_id = f"field-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid4().hex[:6]}"
        image_refs = _decode_uploaded_images(req.images, uploads_dir, trace_id, start_idx=0)
        _, attach_suffix = _save_uploaded_attachments(req.attachments, uploads_dir, trace_id)
        effective_query = (raw_query + attach_suffix).strip() if attach_suffix else raw_query

        initial = create_initial_state(
            trace_id=trace_id,
            device_id=target_device,
            start_time=resolved_start,
            end_time=resolved_end,
            user_query=effective_query,
            alarm_code=(req.alarm_code or "").strip() or None,
            image_refs=image_refs,
            telemetry_uri="",
        )

        with lock:
            _init_live_tracker(trace_id, initial)
            client_map[req.client_id] = trace_id

        audit_store.record(
            level="INFO",
            category="DIAGNOSIS",
            actor="field-mobile",
            device_id=initial.context.device_id,
            action="DIAGNOSIS_SUBMITTED",
            summary=f"发起诊断 {trace_id}（设备 {initial.context.device_id}）",
            detail=f"window={resolved_start or '-'}..{resolved_end or '-'}",
        )

        def _worker():
            from src.orchestrator.runner import run_diagnosis

            archive_file = archives_dir / f"{trace_id}.json"
            with log_context(trace_id=trace_id, thread_id=trace_id, graph_name="diagnosis"):
                try:
                    result = run_diagnosis(
                        initial,
                        archive_path=str(archive_file),
                        on_node_update=lambda node_name, node_out: _on_graph_node_update(trace_id, node_name, node_out),
                    )
                    final_state = DiagnosisState.model_validate(result)
                    _finalize_live_job(trace_id, final_state)
                    audit_store.record(
                        level="INFO",
                        category="DIAGNOSIS",
                        actor="orchestrator",
                        device_id=final_state.context.device_id,
                        action="DIAGNOSIS_COMPLETED",
                        summary=f"诊断 {trace_id} 完成（{final_state.alert.severity.value}）",
                    )
                except Exception as exc:
                    logger.exception("诊断任务失败 trace=%s", trace_id)
                    _fail_live_job(
                        trace_id,
                        exc,
                        is_new_session=True,
                        client_id=req.client_id,
                        cleanup_images=image_refs,
                    )
                    audit_store.record(
                        level="ERROR",
                        category="DIAGNOSIS",
                        actor="orchestrator",
                        device_id=initial.context.device_id,
                        action="DIAGNOSIS_FAILED",
                        summary=f"诊断 {trace_id} 失败",
                        detail=f"{type(exc).__name__}: {exc}",
                    )

        executor.submit(_worker)
        return _summarize_state(initial, job_status="RUNNING")

    # ---------------- 实时 SCADA 查询与手册直查 ----------------

    @app.get("/api/telemetry", dependencies=[Depends(_require_lan_auth)])
    def get_telemetry(
        device_id: str = Query(default="", max_length=80),
        mode: str = Query(default="", max_length=16),
        start_time: str = Query(default="", max_length=64),
        end_time: str = Query(default="", max_length=64),
        lookback_minutes: int | None = Query(default=None, ge=1, le=43200),
    ) -> dict[str, Any]:
        devices = _merged_devices()
        target_dev = device_id.strip() or (devices[0]["device_id"] if devices else "")
        eff_lookback = lookback_minutes if (lookback_minutes is not None or start_time.strip()) else 30
        if not target_dev:
            return _empty_series_payload("", eff_lookback)

        reg = device_registry.list_registered().get(target_dev, {})
        try:
            res = query_device_scada_series(
                target_dev,
                start_time=start_time,
                end_time=end_time,
                mode=mode,
                lookback_minutes=eff_lookback,
                threshold_overrides=reg.get("threshold_overrides"),
                csv_fallback="",
                max_buckets=260,
            )
        except LookupError as exc:
            if count_live_telemetry(target_dev) == 0:
                return _empty_series_payload(target_dev, eff_lookback)
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        freshness, age_sec = classify_freshness(reg.get("last_ingested_at", ""))
        res["device_status"] = {
            "freshness": freshness,
            "age_seconds": age_sec,
            "operational_mode": reg.get("operational_mode") or "ACTIVE",
            "last_ingested_at": reg.get("last_ingested_at", ""),
            "ingested_frames": int(reg.get("ingested_frames") or 0),
            "display_name": reg.get("display_name") or target_dev,
            "location": reg.get("location") or "",
        }
        s_txt = (res.get("start_time") or "")[5:19].replace("T", " ")
        e_txt = (res.get("end_time") or "")[5:19].replace("T", " ")
        res["label"] = (
            f"实时演绎 · {s_txt} → 现在 ({e_txt[-8:]})"
            if res.get("is_live")
            else f"区间查看 · {s_txt} ~ {e_txt}"
        )
        return res

    @app.get("/api/manual", dependencies=[Depends(_require_lan_or_local)])
    def get_manual_index() -> list[dict[str, Any]]:
        return [
            {
                "index": ch["index"],
                "title": ch["title"],
                "short_title": ch["short_title"],
                "hanzi_count": ch["hanzi_count"],
                "sections": ch["sections"],
            }
            for ch in chapters_cache
        ]

    @app.get("/api/manual/chapters/{index}", dependencies=[Depends(_require_lan_or_local)])
    def get_manual_chapter(index: int) -> dict[str, Any]:
        for ch in chapters_cache:
            if ch["index"] == index:
                return {
                    "index": ch["index"],
                    "title": ch["title"],
                    "hanzi_count": ch["hanzi_count"],
                    "sections": ch["sections"],
                    "blocks": _markdown_to_blocks(ch["raw"], ch["index"]),
                }
        raise HTTPException(status_code=404, detail="章节不存在")

    @app.get("/api/manual/search", dependencies=[Depends(_require_lan_or_local)])
    def search_manual(q: str = Query(default="", max_length=120)) -> list[dict[str, Any]]:
        keyword = q.strip()
        if not keyword:
            return []
        terms = [t for t in re.split(r"\s+", keyword) if t]
        hits: list[dict[str, Any]] = []
        for ch in chapters_cache:
            current_sec_id = ""
            current_sec_title = ch["title"]
            sec_idx = 0
            for para in ch["raw"].split("\n\n"):
                text = para.strip()
                if not text:
                    continue
                if text.startswith("### "):
                    sec_idx += 1
                    current_sec_id = f"sec-{ch['index']}-{sec_idx}"
                    current_sec_title = text.splitlines()[0][4:].strip()
                score = sum(text.lower().count(t.lower()) for t in terms)
                if score > 0:
                    clean_snippet = re.sub(r"[#*|`-]+", " ", text)
                    clean_snippet = re.sub(r"\s+", " ", clean_snippet).strip()
                    hits.append(
                        {
                            "chapter_index": ch["index"],
                            "chapter_title": ch["short_title"],
                            "section_id": current_sec_id,
                            "section_title": current_sec_title,
                            "score": score,
                            "snippet": clean_snippet[:160] + ("…" if len(clean_snippet) > 160 else ""),
                        }
                    )
        hits.sort(key=lambda item: (-item["score"], item["chapter_index"]))
        return hits[:20]

    # ---------------- 外部网关接入（PLC / OPC-UA / MQTT / SIS / DCS） ----------------

    @app.get("/api/scada/devices", dependencies=[Depends(_require_lan_or_local)])
    def get_scada_devices() -> list[dict[str, Any]]:
        return _active_devices()

    @app.get("/api/scada/series", dependencies=[Depends(_require_lan_or_local)])
    def get_scada_device_series(
        device_id: str = Query(default="", max_length=80),
        mode: str = Query(default="", max_length=16),
        start_time: str = Query(default="", max_length=64),
        end_time: str = Query(default="", max_length=64),
        lookback_minutes: int | None = Query(default=None, ge=1, le=43200),
        exact_window: bool = Query(default=False),
    ) -> dict[str, Any]:
        sim_url = _active_sim_url()
        if sim_url:
            qs = urllib.parse.urlencode(
                {
                    k: v
                    for k, v in {
                        "device_id": device_id.strip(),
                        "mode": mode,
                        "start_time": start_time,
                        "end_time": end_time,
                        "lookback_minutes": "" if lookback_minutes is None else str(lookback_minutes),
                        "exact_window": "true" if exact_window else "false",
                    }.items()
                    if v != ""
                }
            )
            try:
                return _sim_http_get(sim_url, f"/api/sim/series?{qs}")
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise HTTPException(status_code=exc.code, detail=detail) from exc
            except Exception as exc:
                raise HTTPException(status_code=503, detail=f"无法读取测试工具时序：{exc}") from exc

        devices = _merged_devices()
        target_dev = device_id.strip() or (devices[0]["device_id"] if devices else "")
        if not target_dev:
            return _empty_series_payload("", lookback_minutes)

        reg = device_registry.list_registered().get(target_dev, {})
        try:
            res = query_device_scada_series(
                target_dev,
                start_time=start_time,
                end_time=end_time,
                mode=mode,
                lookback_minutes=lookback_minutes,
                threshold_overrides=reg.get("threshold_overrides"),
                csv_fallback="",
                exact_window=exact_window,
            )
        except LookupError as exc:
            if count_live_telemetry(target_dev) == 0:
                return _empty_series_payload(target_dev, lookback_minutes)
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        freshness, age_sec = classify_freshness(reg.get("last_ingested_at", ""))
        res["device_status"] = {
            "freshness": freshness,
            "age_seconds": age_sec,
            "operational_mode": reg.get("operational_mode") or "ACTIVE",
            "last_ingested_at": reg.get("last_ingested_at", ""),
            "ingested_frames": int(reg.get("ingested_frames") or 0),
            "display_name": reg.get("display_name") or target_dev,
            "location": reg.get("location") or "",
        }
        res["channels"] = build_default_channel_schemas(reg.get("threshold_overrides"))
        return res

    @app.get("/api/scada/channel-metrics", dependencies=[Depends(_require_lan_or_local)])
    def get_scada_channel_metrics(
        device_id: str = Query(min_length=1, max_length=80),
        channel: str = Query(min_length=1, max_length=32),
        start_time: str = Query(default="", max_length=64),
        end_time: str = Query(default="", max_length=64),
    ) -> dict[str, Any]:
        sim_url = _active_sim_url()
        if sim_url:
            qs = urllib.parse.urlencode(
                {
                    "device_id": device_id.strip(),
                    "channel": channel.strip(),
                    "start_time": start_time,
                    "end_time": end_time,
                }
            )
            try:
                return _sim_http_get(sim_url, f"/api/sim/channel-metrics?{qs}")
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise HTTPException(status_code=exc.code, detail=detail) from exc
            except Exception as exc:
                raise HTTPException(status_code=503, detail=f"无法读取测试工具计算指标：{exc}") from exc

        reg = device_registry.list_registered().get(device_id.strip(), {})
        try:
            return compute_channel_window_metrics(
                device_id.strip(),
                channel.strip(),
                start_time=start_time,
                end_time=end_time,
                threshold_overrides=reg.get("threshold_overrides"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def _stream_scada_sse(
        request: Request,
        device_id: str,
        after_ts: str,
        max_events: int,
    ) -> StreamingResponse:
        """首次全量拉取历史后，通过 SSE 增量推送每秒最新单帧（兼容真实库与测试工具双域）。"""
        target_dev = device_id.strip()

        async def _sse_gen():
            cursor = after_ts.strip()
            initial_mode = "SIMULATOR" if _active_sim_url() else "REAL"
            sim_epoch: int | None = None
            sent = 0
            idle_ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                sim_url = _active_sim_url()
                cur_mode = "SIMULATOR" if sim_url else "REAL"
                if cur_mode != initial_mode:
                    yield f"event: reset\ndata: {json.dumps({'mode': cur_mode})}\n\n"
                    break

                dev_id = target_dev
                if not dev_id:
                    devs = await asyncio.to_thread(_active_devices)
                    dev_id = str(devs[0]["device_id"]) if devs else ""

                frames: list[dict[str, Any]] = []
                meta: dict[str, Any] | None = None
                if dev_id:
                    if sim_url:
                        qs = urllib.parse.urlencode({"device_id": dev_id, "after_ts": cursor, "limit": 60})
                        try:
                            delta = await asyncio.to_thread(_sim_http_get, sim_url, f"/api/sim/delta?{qs}")
                            if isinstance(delta, dict):
                                cur_epoch = delta.get("epoch")
                                if sim_epoch is not None and cur_epoch is not None and cur_epoch != sim_epoch:
                                    yield f"event: reset\ndata: {json.dumps({'epoch': cur_epoch})}\n\n"
                                    break
                                if sim_epoch is None and cur_epoch is not None:
                                    sim_epoch = cur_epoch
                                frames = list(delta.get("frames") or [])
                                meta = delta.get("device_meta")
                        except Exception:
                            frames = []
                    else:
                        frames = await asyncio.to_thread(query_scada_frames_after, dev_id, cursor, limit=60)
                        if frames:
                            devs = await asyncio.to_thread(_merged_devices)
                            meta = next((d for d in devs if d["device_id"] == dev_id), None)

                if frames:
                    idle_ticks = 0
                    for pt in frames:
                        cursor = str(pt["ts"])
                        payload = json.dumps(
                            {
                                "device_id": dev_id,
                                "point": pt,
                                "device_meta": meta,
                                "mode": cur_mode,
                            },
                            ensure_ascii=False,
                        )
                        yield f"event: frame\ndata: {payload}\n\n"
                        sent += 1
                        if max_events > 0 and sent >= max_events:
                            return
                else:
                    idle_ticks += 1
                    if idle_ticks >= 40:
                        idle_ticks = 0
                        yield ": keepalive\n\n"

                await asyncio.sleep(0.35 if sim_url else 0.5)

        return StreamingResponse(
            _sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/scada/stream", dependencies=[Depends(_require_lan_or_local)])
    async def stream_public_scada(
        request: Request,
        device_id: str = Query(default="", max_length=80),
        after_ts: str = Query(default="", max_length=64),
        max_events: int = Query(default=0, ge=0, le=500),
    ) -> StreamingResponse:
        return await _stream_scada_sse(request, device_id, after_ts, max_events)

    @app.get("/api/console/scada/stream", dependencies=[Depends(_require_local_console)])
    async def stream_console_scada(
        request: Request,
        device_id: str = Query(default="", max_length=80),
        after_ts: str = Query(default="", max_length=64),
        max_events: int = Query(default=0, ge=0, le=500),
    ) -> StreamingResponse:
        return await _stream_scada_sse(request, device_id, after_ts, max_events)

    @app.post("/api/scada/ingest", dependencies=[Depends(_require_lan_or_local)])
    def ingest_scada_batch(req: ScadaIngestRequest, request: Request) -> dict[str, Any]:
        """供采集网关向实时表 ``scada_telemetry`` 推送新帧，并触发实时阈值锁存检测。"""
        try:
            result = ingest_scada_frames([item.model_dump() for item in req.frames])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        for dev_id, info in result.get("device_latest", {}).items():
            device_registry.touch_ingest(dev_id, info["latest_ts"], info["count"])

        actor = request.headers.get("X-PHM-Device", "").strip() or _client_ip(request) or "gateway"
        _record_scada_latch_transitions(result.get("devices", []), actor)
        return result

    def _capture_device_latest_snapshot(device_id: str) -> dict[str, Any] | None:
        try:
            series_res = query_device_scada_series(
                device_id.strip(),
                lookback_minutes=5,
                csv_fallback="",
                max_buckets=10,
            )
            return series_res.get("latest_point")
        except Exception:
            return None

    def _create_work_order_record(req: WorkOrderCreateRequest, actor: str) -> dict[str, Any]:
        snapshot = _capture_device_latest_snapshot(req.device_id) if req.status == "COMPLETED" else None
        try:
            created = work_order_store.create_work_order(
                device_id=req.device_id,
                work_type=req.work_type,
                status=req.status,
                fault_summary=req.fault_summary,
                actions_taken=req.actions_taken,
                engineer=req.engineer,
                incident_id=req.incident_id,
                archive_trace_id=req.archive_trace_id,
                parts_used=req.parts_used,
                post_snapshot=snapshot,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if created["incident_id"]:
            inc = incident_store.get_incident(created["incident_id"])
            if inc is not None and inc["status"] == "OPEN":
                incident_store.update_status(
                    created["incident_id"],
                    "ACKNOWLEDGED",
                    actor=created["engineer"],
                    note=f"已开立工单 {created['work_order_id']}",
                    work_order_id=created["work_order_id"],
                )

        audit_store.record(
            level="INFO",
            category="WORKORDER",
            actor=created["engineer"] or actor,
            device_id=created["device_id"],
            action="WORK_ORDER_CREATED",
            summary=f"{'留档完工' if created['status'] == 'COMPLETED' else '开立检修'}工单 {created['work_order_id']}（设备 {created['device_id']}）",
            detail=created["fault_summary"][:200],
        )
        return created

    def _complete_work_order_record(work_order_id: str, req: WorkOrderCompleteRequest, actor: str) -> dict[str, Any]:
        existing = work_order_store.get_work_order(work_order_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="未找到指定维修工单")
        snapshot = _capture_device_latest_snapshot(existing["device_id"])
        try:
            completed = work_order_store.complete_work_order(
                work_order_id,
                fault_summary=req.fault_summary,
                actions_taken=req.actions_taken,
                parts_used=req.parts_used,
                engineer=req.engineer,
                archive_trace_id=req.archive_trace_id,
                post_snapshot=snapshot,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if completed is None:
            raise HTTPException(status_code=404, detail="未找到指定维修工单")
        audit_store.record(
            level="INFO",
            category="WORKORDER",
            actor=completed["engineer"] or actor,
            device_id=completed["device_id"],
            action="WORK_ORDER_COMPLETED",
            summary=f"工单 {completed['work_order_id']} 完工留档（设备 {completed['device_id']}）",
            detail=completed["actions_taken"][:200],
        )
        return completed

    @app.get("/api/work-orders", dependencies=[Depends(_require_lan_or_local)])
    def list_field_work_orders(
        device_id: str = Query(default="", max_length=80),
        status: str = Query(default="", max_length=32),
        work_type: str = Query(default="", max_length=32),
        q: str = Query(default="", max_length=120),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        return work_order_store.list_work_orders(device_id=device_id, status=status, work_type=work_type, q=q, limit=limit)

    @app.get("/api/work-orders/{work_order_id}", dependencies=[Depends(_require_lan_or_local)])
    def get_field_work_order(work_order_id: str) -> dict[str, Any]:
        wo = work_order_store.get_work_order(work_order_id)
        if wo is None:
            raise HTTPException(status_code=404, detail="未找到指定维修工单")
        return wo

    @app.post("/api/work-orders", dependencies=[Depends(_require_lan_or_local)])
    def create_field_work_order(req: WorkOrderCreateRequest, request: Request) -> dict[str, Any]:
        actor = request.headers.get("X-PHM-Device", "").strip() or _client_ip(request) or "field-engineer"
        return _create_work_order_record(req, actor)

    @app.post("/api/work-orders/{work_order_id}/complete", dependencies=[Depends(_require_lan_or_local)])
    def complete_field_work_order(work_order_id: str, req: WorkOrderCompleteRequest, request: Request) -> dict[str, Any]:
        actor = request.headers.get("X-PHM-Device", "").strip() or _client_ip(request) or "field-engineer"
        return _complete_work_order_record(work_order_id, req, actor)

    @app.get("/api/incidents", dependencies=[Depends(_require_lan_or_local)])
    def list_public_incidents(include_resolved: bool = Query(default=False)) -> list[dict[str, Any]]:
        evaluate_and_latch_scada_incidents(incident_store, device_configs=device_registry.list_registered())
        return incident_store.list_incidents(include_resolved=include_resolved)

    @app.post("/api/incidents/ingest", dependencies=[Depends(_require_lan_or_local)])
    def ingest_supervisory_incident(req: SupervisoryIngestRequest, request: Request) -> dict[str, Any]:
        target_store = sim_incident_store if request.headers.get("X-PHM-Simulator") == "1" else incident_store
        try:
            item = target_store.ingest_or_create(
                device_id=req.device_id,
                source=req.source,
                severity=req.severity,
                code=req.code,
                title=req.title,
                detail=req.detail,
                reporter=req.reporter,
                external_ref=req.external_ref,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_store.record(
            level="WARNING" if item["severity"] == "WARNING" else "ERROR",
            category="INCIDENT",
            actor=item["reporter"] or req.source,
            device_id=item["device_id"],
            action="INCIDENT_INGESTED",
            summary=f"[{item['severity']}] {item['title']}",
            detail=f"id={item['incident_id']} ref={item['external_ref'] or '-'}",
        )
        return item

    @app.post("/api/incidents/{incident_id}/resolve", dependencies=[Depends(_require_lan_or_local)])
    def resolve_supervisory_incident(incident_id: str, request: Request) -> dict[str, Any]:
        target_store = sim_incident_store if request.headers.get("X-PHM-Simulator") == "1" else incident_store
        updated = target_store.update_status(
            incident_id,
            "RESOLVED",
            actor="外部监管接口",
            note="监管系统自动消警",
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="未找到指定报警记录")
        if updated.get("source") == "SCADA_MONITOR":
            devs = _active_devices()
            dev_meta = next((d for d in devs if d["device_id"] == updated["device_id"]), None)
            wm = dev_meta["max_time"] if dev_meta else updated.get("window_end", "")
            if wm:
                target_store.set_scada_watermark(updated["device_id"], wm)
        audit_store.record(
            level="INFO",
            category="INCIDENT",
            actor="外部监管接口",
            device_id=updated["device_id"],
            action="INCIDENT_RESOLVED",
            summary=f"消除报警 {incident_id}",
        )
        return updated

    # ---------------- PC 桌面控制台本机专享管理接口 ----------------

    def _probe_single_simulator(url: str) -> dict[str, Any] | None:
        base = (url or "").strip().rstrip("/")
        if not base:
            return None
        try:
            with urllib.request.urlopen(f"{base}/api/sim/ping", timeout=0.35) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("service") == "centripump-plant-simulator":
                    return {"url": base, **data}
        except Exception:
            return None
        return None

    def _scan_simulators(port_start: int, port_end: int) -> list[dict[str, Any]]:
        lo = max(1024, min(port_start, port_end))
        hi = min(65535, max(port_start, port_end))
        if hi - lo > 49:
            hi = lo + 49
        candidates = [f"http://127.0.0.1:{p}" for p in range(lo, hi + 1)]
        found: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=12) as pool:
            for item in pool.map(_probe_single_simulator, candidates):
                if item is not None:
                    found.append(item)
        return found

    def _post_simulator_action(sim_url: str, payload: dict[str, Any], *, timeout: float = 4.0) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{sim_url.rstrip('/')}/api/sim/action",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    def _connect_simulator(sim_url: str) -> dict[str, Any]:
        """双域完全隔离：仅检验平行模拟器存活、同步 SIS 接口密钥并确保 1x 运行，绝不开启生产库推流。"""
        ping = _probe_single_simulator(sim_url)
        if ping is None:
            raise ValueError(f"在 {sim_url} 未发现可用的 CentriPump 外部现场模拟器")
        try:
            _post_simulator_action(
                sim_url,
                {
                    "action": "configure_gateway",
                    "target_url": f"http://127.0.0.1:{lan_port}",
                    "api_key": lan_runtime["key"],
                },
            )
        except Exception:
            pass
        if ping.get("paused"):
            _post_simulator_action(sim_url, {"action": "set_speed", "speed_multiplier": 1.0})
        return _probe_single_simulator(sim_url) or ping

    def _build_settings_summary(*, probe_sim: bool = False) -> dict[str, Any]:
        raw = settings_store.get_all()
        try:
            p_start = int(raw.get("sim_port_start", "8768"))
        except ValueError:
            p_start = 8768
        try:
            p_end = int(raw.get("sim_port_end", "8778"))
        except ValueError:
            p_end = 8778
        try:
            default_win = max(1, min(1440, int(raw.get("default_window_minutes", "15") or "15")))
        except ValueError:
            default_win = 15
        sim_url = raw.get("sim_url", "").strip()
        sim_info = _probe_single_simulator(sim_url) if (probe_sim and sim_url) else None
        return {
            "data_source_mode": raw.get("data_source_mode", "REAL") if raw.get("data_source_mode") in ("REAL", "SIMULATOR") else "REAL",
            "default_window_minutes": default_win,
            "sim_port_start": p_start,
            "sim_port_end": p_end,
            "sim_url": sim_url,
            "sim_online": bool(sim_info),
            "sim_info": sim_info,
            "real_interface": {
                "db_url": raw.get("real_db_url", ""),
                "db_table": raw.get("real_db_table", "scada_telemetry"),
                "db_interval_sec": int(raw.get("real_db_interval_sec", "5") or "5"),
                "http_url": raw.get("real_http_url", ""),
                "http_auth_header": raw.get("real_http_auth_header", "Authorization"),
                "http_auth_token": raw.get("real_http_auth_token", ""),
                "http_poll_sec": int(raw.get("real_http_poll_sec", "5") or "5"),
                "http_enabled": raw.get("real_http_enabled", "0") == "1",
            },
        }

    @app.get("/api/console/bootstrap", dependencies=[Depends(_require_local_console)])
    def console_bootstrap() -> dict[str, Any]:
        return {
            "version": __version__,
            "started_at": started_at_dt.isoformat(),
            "uptime_sec": int(max(0.0, time_mod.monotonic() - started_monotonic)),
            "connection": _build_connection_snapshot(),
            "alerts": _collect_combined_alerts(include_resolved=False),
            "devices": _active_devices(),
            "real_devices": _merged_devices(),
            "work_orders": work_order_store.list_work_orders(limit=100),
            "sessions": mobile_tracker.list_sessions(),
            "health": _build_health_snapshot(),
            "settings": _build_settings_summary(probe_sim=True),
        }

    @app.get("/api/console/real-devices", dependencies=[Depends(_require_local_console)])
    def console_list_real_devices() -> list[dict[str, Any]]:
        return _merged_devices()

    @app.post("/api/console/settings/real-interface/db-probe", dependencies=[Depends(_require_local_console)])
    def console_probe_real_db(req: RealDbProbeRequest) -> dict[str, Any]:
        try:
            probe = probe_upstream_database(req.db_url, table_name=req.table_name)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"外部数据库连接测试失败：{exc}") from exc
        settings_store.set_many({"real_db_url": req.db_url.strip(), "real_db_table": probe.get("resolved_table", req.table_name)})
        return probe

    @app.post("/api/console/settings/real-interface/db-import", dependencies=[Depends(_require_local_console)])
    def console_import_real_db_devices(req: RealDbImportRequest) -> dict[str, Any]:
        settings_store.set_many(
            {
                "real_db_url": req.db_url.strip(),
                "real_db_table": req.table_name.strip() or "scada_telemetry",
                "real_db_interval_sec": str(req.sync_interval_sec),
            }
        )
        imported: list[dict[str, Any]] = []
        for raw_id in req.device_ids:
            dev_id = raw_id.strip()
            if not dev_id:
                continue
            existing_reg = device_registry.list_registered().get(dev_id, {})
            device_registry.upsert_device(
                dev_id,
                display_name=existing_reg.get("display_name") or dev_id,
                location=existing_reg.get("location") or "",
                source_db_url=req.db_url.strip(),
                source_table=req.table_name.strip() or "scada_telemetry",
                sync_enabled=req.sync_enabled,
                sync_interval_sec=req.sync_interval_sec,
                reset_cursor=True,
            )
            try:
                sync_res = db_sync_manager.sync_one(dev_id, actor="pc-console")
            except Exception as exc:
                sync_res = {"device_id": dev_id, "error": str(exc)}
            imported.append(sync_res)
        if req.sync_enabled:
            db_sync_manager.wake()
        audit_store.record(
            level="INFO",
            category="SYSTEM",
            actor="pc-console",
            action="REAL_DB_CONFIGURED",
            summary=f"配置真实外部数据库并导入 {len(imported)} 台设备（{req.table_name}）",
        )
        return {
            "imported": imported,
            "devices": _merged_devices(),
            "settings": _build_settings_summary(probe_sim=False),
        }

    @app.post("/api/console/settings/real-interface/http", dependencies=[Depends(_require_local_console)])
    def console_save_real_http_interface(req: RealHttpInterfaceRequest) -> dict[str, Any]:
        clean_url = req.http_url.strip()
        sample_count = 0
        detail = "已保存真实 HTTP 拉取配置"
        if req.test_now and clean_url:
            try:
                frames = _fetch_real_http_frames(clean_url, req.auth_header, req.auth_token)
                sample_count = len(frames)
                detail = f"连接成功，接口返回 {sample_count} 帧有效遥测数据"
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"HTTP 接口连通校验失败：{exc}") from exc

        settings_store.set_many(
            {
                "real_http_url": clean_url,
                "real_http_auth_header": req.auth_header.strip() or "Authorization",
                "real_http_auth_token": req.auth_token.strip(),
                "real_http_poll_sec": str(req.poll_sec),
                "real_http_enabled": "1" if (req.enabled and bool(clean_url)) else "0",
            }
        )
        audit_store.record(
            level="INFO",
            category="SYSTEM",
            actor="pc-console",
            action="REAL_HTTP_CONFIGURED",
            summary=f"更新真实 HTTP 拉取接口（enabled={req.enabled}, url={clean_url or '-'}）",
        )
        return {
            "ok": True,
            "sample_count": sample_count,
            "detail": detail,
            "settings": _build_settings_summary(probe_sim=False),
        }

    @app.post("/api/console/settings/display", dependencies=[Depends(_require_local_console)])
    def console_save_display_settings(req: DisplaySettingsRequest) -> dict[str, Any]:
        settings_store.set_many({"default_window_minutes": str(req.default_window_minutes)})
        audit_store.record(
            level="INFO",
            category="SYSTEM",
            actor="pc-console",
            action="DISPLAY_SETTINGS_UPDATED",
            summary=f"更新默认显示范围：{req.default_window_minutes} 分钟",
        )
        return _build_settings_summary(probe_sim=True)

    @app.post("/api/console/settings/simulator/action", dependencies=[Depends(_require_local_console)])
    def console_proxy_simulator_action(req: SimulatorActionProxyRequest) -> dict[str, Any]:
        sim_url = _active_sim_url()
        if not sim_url:
            raise HTTPException(status_code=400, detail="当前未处于测试工具模式，无法执行模拟控制指令")
        try:
            sim_res = _post_simulator_action(sim_url, req.model_dump())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise HTTPException(status_code=exc.code, detail=detail or "模拟动作执行失败") from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"外部测试工具无响应：{exc}") from exc

        if req.action == "reset_plant":
            sim_incident_store.clear_all()
        alerts = _collect_combined_alerts(include_resolved=False)
        devices = _active_devices()
        return {
            "ok": True,
            "simulator": sim_res.get("simulator") if isinstance(sim_res, dict) else None,
            "ping": _probe_single_simulator(sim_url),
            "alerts": alerts,
            "devices": devices,
        }

    def _build_assistant_snapshot(health: dict[str, Any] | None = None) -> dict[str, Any]:
        h = health or _build_health_snapshot()
        return {
            "status": "READY" if h.get("llm_configured") else "CONFIG_REQUIRED",
            "llm_provider": h.get("llm_provider", "deepseek"),
            "llm_provider_label": h.get("llm_provider_label", "DeepSeek"),
            "llm_base_url": h.get("llm_base_url", ""),
            "llm_model": h.get("llm_model", "deepseek-flash"),
            "llm_vision_model": h.get("llm_vision_model", ""),
            "llm_configured": h.get("llm_configured", False),
            "deepseek_configured": h.get("deepseek_configured", False),
            "kb_chunks": h.get("kb_chunks", 0),
            "active_jobs": sum(1 for j in live_jobs.values() if j["status"] == "RUNNING"),
            "archives_count": len(list(archives_dir.glob("*.json"))) if archives_dir.is_dir() else 0,
            "uptime_sec": h.get("uptime_sec", 0),
        }

    @app.get("/api/console/settings", dependencies=[Depends(_require_local_console)])
    def console_get_settings() -> dict[str, Any]:
        health = _build_health_snapshot()
        return {
            **_build_settings_summary(probe_sim=True),
            "connection": _build_connection_snapshot(),
            "sessions": mobile_tracker.list_sessions(),
            "assistant": _build_assistant_snapshot(health),
            "llm": get_public_llm_settings(config_path=llm_config_path),
        }

    @app.get("/api/console/settings/llm", dependencies=[Depends(_require_local_console)])
    def console_get_llm_settings() -> dict[str, Any]:
        return get_public_llm_settings(config_path=llm_config_path)

    @app.post("/api/console/settings/llm", dependencies=[Depends(_require_local_console)])
    def console_save_llm_settings(req: LlmProviderSaveRequest) -> dict[str, Any]:
        try:
            llm_pub = update_provider_config(
                req.provider_id,
                base_url=req.base_url,
                api_key=req.api_key,
                clear_api_key=req.clear_api_key,
                model=req.model,
                vision_model=req.vision_model,
                activate=req.activate,
                config_path=llm_config_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            from src.utils.llm_client import reload_llm_clients

            reload_llm_clients(config_path=llm_config_path)
        except Exception as exc:
            logger.warning("大模型客户端热重载异常：%s", exc)

        target = next((p for p in llm_pub["providers"] if p["id"] == req.provider_id), None)
        label = target["label"] if target else req.provider_id
        action_word = "保存并启用" if req.activate else ("清除密钥" if req.clear_api_key else "保存配置")
        audit_store.record(
            level="INFO",
            category="SYSTEM",
            actor="pc-console",
            action="LLM_PROVIDER_UPDATED",
            summary=f"{action_word}模型厂商：{label}（{target['model'] if target else ''}）",
            detail=f"provider={req.provider_id} base_url={target['base_url'] if target else ''} active={llm_pub['active_provider']}",
        )
        return {
            "ok": True,
            "llm": llm_pub,
            "assistant": _build_assistant_snapshot(),
        }

    @app.post("/api/console/settings/llm/test", dependencies=[Depends(_require_local_console)])
    def console_test_llm_settings(req: LlmProviderTestRequest) -> dict[str, Any]:
        try:
            res = test_provider_connection(
                req.provider_id,
                base_url=req.base_url,
                api_key=req.api_key,
                model=req.model,
                config_path=llm_config_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        audit_store.record(
            level="INFO" if res.get("ok") else "WARNING",
            category="SYSTEM",
            actor="pc-console",
            action="LLM_PROVIDER_TESTED",
            summary=f"连通测试 {res.get('label', req.provider_id)}：{'通过' if res.get('ok') else '失败'}",
            detail=str(res.get("detail") or "")[:200],
        )
        return res

    @app.post("/api/console/settings/scan-simulators", dependencies=[Depends(_require_local_console)])
    def console_scan_simulators(req: ScanSimulatorsRequest) -> dict[str, Any]:
        lo = min(req.port_start, req.port_end)
        hi = max(req.port_start, req.port_end)
        if hi - lo > 49:
            raise HTTPException(status_code=422, detail="端口扫描范围一次最多不超过 50 个端口")
        settings_store.set_many({"sim_port_start": str(lo), "sim_port_end": str(hi)})
        found = _scan_simulators(lo, hi)
        return {"port_start": lo, "port_end": hi, "discovered": found}

    @app.post("/api/console/settings/datasource", dependencies=[Depends(_require_local_console)])
    def console_switch_datasource(req: DataSourceSwitchRequest) -> dict[str, Any]:
        cur = settings_store.get_all()
        p_start = req.sim_port_start or int(cur.get("sim_port_start", "8768") or "8768")
        p_end = req.sim_port_end or int(cur.get("sim_port_end", "8778") or "8778")
        if abs(p_end - p_start) > 49:
            raise HTTPException(status_code=422, detail="端口扫描范围一次最多不超过 50 个端口")

        if req.mode == "SIMULATOR":
            chosen_url = req.sim_url.strip().rstrip("/")
            if not chosen_url:
                discovered = _scan_simulators(p_start, p_end)
                if not discovered:
                    raise HTTPException(
                        status_code=404,
                        detail=f"在 127.0.0.1:{min(p_start, p_end)}–{max(p_start, p_end)} 范围内未发现运行中的测试工具",
                    )
                chosen_url = discovered[0]["url"]
            try:
                sim_info = _connect_simulator(chosen_url)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"接入测试工具失败：{exc}") from exc

            settings_store.set_many(
                {
                    "data_source_mode": "SIMULATOR",
                    "sim_port_start": str(min(p_start, p_end)),
                    "sim_port_end": str(max(p_start, p_end)),
                    "sim_url": chosen_url,
                }
            )
            audit_store.record(
                level="INFO",
                category="SYSTEM",
                actor="pc-console",
                action="DATA_SOURCE_SWITCHED",
                summary=f"已切换为测试工具数据源（{chosen_url}）",
            )
            return {
                **_build_settings_summary(probe_sim=False),
                "sim_online": True,
                "sim_info": sim_info,
                "devices": _active_devices(),
                "alerts": _collect_combined_alerts(include_resolved=False),
            }

        settings_store.set_many(
            {
                "data_source_mode": "REAL",
                "sim_port_start": str(min(p_start, p_end)),
                "sim_port_end": str(max(p_start, p_end)),
            }
        )
        audit_store.record(
            level="INFO",
            category="SYSTEM",
            actor="pc-console",
            action="DATA_SOURCE_SWITCHED",
            summary="已切换为真实设备数据接口模式",
        )
        return {
            **_build_settings_summary(probe_sim=True),
            "devices": _active_devices(),
            "alerts": _collect_combined_alerts(include_resolved=False),
        }

    @app.post("/api/console/settings/simulator/push-history", dependencies=[Depends(_require_local_console)])
    def console_simulator_push_history(hours: int = Query(default=1, ge=1, le=24)) -> dict[str, Any]:
        cur = settings_store.get_all()
        sim_url = cur.get("sim_url", "").strip()
        if not sim_url or _probe_single_simulator(sim_url) is None:
            raise HTTPException(status_code=404, detail="当前未接入在线测试工具")
        try:
            res = _post_simulator_action(sim_url, {"action": "push_history", "hours": hours}, timeout=12.0)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"推送历史数据失败：{exc}") from exc
        return {
            "push_result": res.get("push_result", {}),
            "devices": _merged_devices(),
            "alerts": _collect_combined_alerts(include_resolved=False),
        }

    @app.get("/api/console/devices", dependencies=[Depends(_require_local_console)])
    def console_list_devices() -> list[dict[str, Any]]:
        return _active_devices()

    @app.post("/api/console/devices", dependencies=[Depends(_require_local_console)])
    def console_register_device(req: DeviceRegisterRequest) -> dict[str, Any]:
        try:
            saved = device_registry.upsert_device(
                req.device_id,
                display_name=req.display_name,
                location=req.location,
                rated_flow=req.rated_flow,
                rated_head=req.rated_head,
                notes=req.notes,
                operational_mode=req.operational_mode,
                threshold_overrides=req.threshold_overrides,
                source_db_url=req.source_db_url,
                source_table=req.source_table,
                sync_enabled=req.sync_enabled,
                sync_interval_sec=req.sync_interval_sec,
                reset_cursor=req.reset_cursor,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if saved.get("sync_enabled"):
            db_sync_manager.wake()
        audit_store.record(
            level="INFO",
            category="CONSOLE",
            actor="pc-console",
            device_id=saved["device_id"],
            action="DEVICE_UPSERT",
            summary=f"登记/更新设备台账 {saved['device_id']}（{saved['display_name']} · {saved['operational_mode']}）",
            detail=f"location={saved['location'] or '-'}, sync_enabled={saved['sync_enabled']}",
        )
        return {"device": saved, "devices": _merged_devices()}

    @app.post("/api/console/devices/{device_id}/mode", dependencies=[Depends(_require_local_console)])
    def console_set_device_mode(device_id: str, req: DeviceModeUpdateRequest) -> dict[str, Any]:
        try:
            saved = device_registry.set_operational_mode(device_id, req.operational_mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if saved is None:
            raise HTTPException(status_code=404, detail="未找到指定设备")
        audit_store.record(
            level="INFO",
            category="CONSOLE",
            actor="pc-console",
            device_id=device_id,
            action="DEVICE_MODE_CHANGED",
            summary=f"设备 {device_id} 运行管控模式切换为 {saved['operational_mode']}",
        )
        return {"device": saved, "devices": _merged_devices(), "alerts": _collect_combined_alerts(include_resolved=False)}

    @app.post("/api/console/devices/test-db", dependencies=[Depends(_require_local_console)])
    def console_test_device_db(req: DeviceDbProbeRequest) -> dict[str, Any]:
        try:
            return probe_upstream_database(
                req.source_db_url,
                table_name=req.source_table,
                device_id=req.device_id,
            )
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"数据库连接校验失败：{exc}") from exc

    @app.post("/api/console/devices/sync-all", dependencies=[Depends(_require_local_console)])
    def console_sync_all_devices() -> dict[str, Any]:
        summary = db_sync_manager.sync_all_enabled(actor="pc-console")
        return {
            **summary,
            "devices": _merged_devices(),
            "alerts": _collect_combined_alerts(include_resolved=False),
        }

    @app.post("/api/console/devices/{device_id}/sync", dependencies=[Depends(_require_local_console)])
    def console_sync_single_device(device_id: str) -> dict[str, Any]:
        try:
            res = db_sync_manager.sync_one(device_id, actor="pc-console")
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"同步失败：{exc}") from exc
        return {
            "sync": res,
            "devices": _merged_devices(),
            "alerts": _collect_combined_alerts(include_resolved=False),
        }

    @app.delete("/api/console/devices/{device_id}", dependencies=[Depends(_require_local_console)])
    def console_delete_device(
        device_id: str,
        purge_telemetry: bool = Query(default=False),
    ) -> dict[str, Any]:
        dev = device_id.strip()
        removed_reg = device_registry.delete_device(dev)
        purged_frames = 0
        if purge_telemetry:
            purged_frames = delete_device_telemetry(dev)
            incident_store.clear_scada_watermark(dev)
        if not removed_reg and purged_frames == 0:
            raise HTTPException(status_code=404, detail="未找到指定设备")
        audit_store.record(
            level="WARNING",
            category="CONSOLE",
            actor="pc-console",
            device_id=dev,
            action="DEVICE_DELETED",
            summary=f"移除设备 {dev} 台账记录" + (f"并清除 {purged_frames} 帧时序" if purged_frames else ""),
        )
        return {
            "deleted": True,
            "device_id": dev,
            "purged_frames": purged_frames,
            "devices": _merged_devices(),
            "alerts": _collect_combined_alerts(include_resolved=False),
        }

    @app.get("/api/console/mobile/sessions", dependencies=[Depends(_require_local_console)])
    def console_mobile_sessions() -> dict[str, Any]:
        return {
            "connection": _build_connection_snapshot(),
            "sessions": mobile_tracker.list_sessions(),
        }

    @app.post("/api/console/mobile/sessions/{session_id}/kick", dependencies=[Depends(_require_local_console)])
    def console_kick_mobile_session(session_id: str) -> dict[str, Any]:
        ok = mobile_tracker.kick_session(session_id)
        if not ok:
            raise HTTPException(status_code=404, detail="未找到指定手机会话")
        audit_store.record(
            level="WARNING",
            category="AUTH",
            actor="pc-console",
            action="SESSION_KICKED",
            summary=f"强制下线手机终端会话 {session_id}",
        )
        return {"kicked": True, "session_id": session_id, "sessions": mobile_tracker.list_sessions()}

    @app.delete("/api/console/mobile/sessions/{session_id}", dependencies=[Depends(_require_local_console)])
    def console_delete_mobile_session(session_id: str) -> dict[str, Any]:
        ok = mobile_tracker.delete_session(session_id)
        if not ok:
            raise HTTPException(status_code=404, detail="未找到指定终端会话")
        audit_store.record(
            level="INFO",
            category="AUTH",
            actor="pc-console",
            action="SESSION_DELETED",
            summary=f"删除终端会话记录 {session_id}",
        )
        return {"deleted": True, "session_id": session_id, "sessions": mobile_tracker.list_sessions()}

    @app.post("/api/console/mobile/sessions/prune", dependencies=[Depends(_require_local_console)])
    def console_prune_mobile_sessions(include_loopback: bool = Query(default=False)) -> dict[str, Any]:
        removed = mobile_tracker.prune_sessions(remove_revoked=True, remove_loopback=include_loopback)
        if removed > 0:
            audit_store.record(
                level="INFO",
                category="AUTH",
                actor="pc-console",
                action="SESSIONS_PRUNED",
                summary=f"清理已失效/本机测试终端会话 {removed} 条",
            )
        return {"removed": removed, "sessions": mobile_tracker.list_sessions()}

    @app.post("/api/console/lan/rotate-key", dependencies=[Depends(_require_local_console)])
    def console_rotate_lan_key(req: RotateKeyRequest) -> dict[str, Any]:
        candidate = req.new_key.strip() or secrets.token_urlsafe(18)
        try:
            saved = save_lan_key(key_persist_dir, candidate)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        lan_runtime["key"] = saved
        if discovery_responder is not None:
            discovery_responder.secret_key = saved
        mobile_tracker.clear_all_on_key_rotate()
        audit_store.record(
            level="WARNING",
            category="AUTH",
            actor="pc-console",
            action="LAN_KEY_ROTATED",
            summary="更换局域网访问密钥并注销全部历史终端会话",
        )
        return {
            "rotated": True,
            "connection": _build_connection_snapshot(),
            "sessions": mobile_tracker.list_sessions(),
        }

    @app.get("/api/console/alerts", dependencies=[Depends(_require_local_console)])
    def console_alerts(include_resolved: bool = Query(default=False)) -> dict[str, Any]:
        return _collect_combined_alerts(include_resolved=include_resolved)

    @app.get("/api/console/alerts/export.csv", dependencies=[Depends(_require_local_console)])
    def console_export_alerts_csv(include_resolved: bool = Query(default=True)) -> Response:
        alerts = _collect_combined_alerts(include_resolved=include_resolved)
        csv_text = format_incidents_csv(alerts["items"])
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="centripump-alerts-{stamp}.csv"'},
        )

    @app.get("/api/console/scada/export.csv", dependencies=[Depends(_require_local_console)])
    def console_export_scada_csv(
        device_id: str = Query(default="", max_length=80),
        mode: str = Query(default="", max_length=16),
        start_time: str = Query(default="", max_length=64),
        end_time: str = Query(default="", max_length=64),
        lookback_minutes: int | None = Query(default=None, ge=1, le=43200),
    ) -> Response:
        devices = _merged_devices()
        target_dev = device_id.strip() or (devices[0]["device_id"] if devices else "")
        if not target_dev:
            csv_text = format_series_csv("NONE", [])
            return Response(
                content=csv_text,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="scada-empty.csv"'},
            )
        try:
            res = query_device_scada_series(
                target_dev,
                start_time=start_time,
                end_time=end_time,
                mode=mode,
                lookback_minutes=lookback_minutes,
                csv_fallback="",
                max_buckets=20000,
            )
            series = res["series"]
        except LookupError:
            series = []
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        csv_text = format_series_csv(target_dev, series)
        safe_dev = re.sub(r"[^A-Za-z0-9._-]+", "_", target_dev)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="scada-{safe_dev}-{stamp}.csv"'},
        )

    def _create_incident_impl(
        req: ManualIncidentRequest,
        *,
        include_resolved: bool = False,
        default_actor: str = "pc-console",
    ) -> dict[str, Any]:
        target_store = sim_incident_store if _active_sim_url() else incident_store
        try:
            created = target_store.ingest_or_create(
                device_id=req.device_id,
                source=req.source,
                severity=req.severity,
                code=req.code,
                title=req.title,
                detail=req.detail,
                reporter=req.reporter,
                external_ref=req.external_ref,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_store.record(
            level="WARNING" if created["severity"] == "WARNING" else "ERROR",
            category="INCIDENT",
            actor=created["reporter"] or default_actor,
            device_id=created["device_id"],
            action="INCIDENT_CREATED",
            summary=f"[{created['severity']}] {created['title']}",
            detail=f"id={created['incident_id']}",
        )
        return {"incident": created, "alerts": _collect_combined_alerts(include_resolved=include_resolved)}

    def _update_incident_status_impl(
        incident_id: str,
        req: IncidentStatusUpdateRequest,
        *,
        include_resolved: bool = False,
    ) -> dict[str, Any]:
        target_store = sim_incident_store if _active_sim_url() else incident_store
        existing = target_store.get_incident(incident_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="未找到指定报警记录")

        verified_wo_id = ""
        if req.status == "RESOLVED":
            candidate_wo_id = req.work_order_id.strip().upper()
            if not candidate_wo_id:
                raise HTTPException(status_code=422, detail="消除报警工单必须填入工单号")
            wo = work_order_store.get_work_order(candidate_wo_id)
            if wo is not None:
                if wo["device_id"] != existing["device_id"]:
                    raise HTTPException(
                        status_code=422,
                        detail=f"工单 {candidate_wo_id} 归属设备 {wo['device_id']}，与报警设备 {existing['device_id']} 不一致",
                    )
                if wo.get("status") != "COMPLETED":
                    raise HTTPException(
                        status_code=422,
                        detail=f"工单 {candidate_wo_id} 尚处于检修进行中，请先完工留档后再消除警报",
                    )
                verified_wo_id = wo["work_order_id"]
            else:
                verified_wo_id = candidate_wo_id

        updated = target_store.update_status(
            incident_id,
            req.status,
            actor=req.actor,
            note=req.note,
            work_order_id=verified_wo_id,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="未找到指定报警记录")

        if req.status == "RESOLVED" and verified_wo_id:
            if work_order_store.get_work_order(verified_wo_id) is not None:
                work_order_store.bind_incident(verified_wo_id, incident_id)
            devs = _active_devices()
            dev_meta = next((d for d in devs if d["device_id"] == existing["device_id"]), None)
            candidates = [ts for ts in (dev_meta["max_time"] if dev_meta else "", existing.get("window_end", "")) if ts]
            if candidates:
                target_store.set_scada_watermark(existing["device_id"], max(candidates))

        audit_store.record(
            level="INFO",
            category="INCIDENT",
            actor=req.actor.strip() or "控制台值班员",
            device_id=updated["device_id"],
            action=f"INCIDENT_{updated['status']}",
            summary=(
                f"凭维修工单 {verified_wo_id} 消除报警 {incident_id}"
                if req.status == "RESOLVED" and verified_wo_id
                else f"报警 {incident_id} 状态变更为 {updated['status']}"
            ),
            detail=req.note.strip(),
        )
        return {"incident": updated, "alerts": _collect_combined_alerts(include_resolved=include_resolved)}

    @app.get("/api/alerts", dependencies=[Depends(_require_lan_or_local)])
    def list_lan_alerts(include_resolved: bool = Query(default=False)) -> dict[str, Any]:
        return _collect_combined_alerts(include_resolved=include_resolved)

    @app.post("/api/incidents", dependencies=[Depends(_require_lan_or_local)])
    def create_lan_incident(
        req: ManualIncidentRequest,
        request: Request,
        include_resolved: bool = Query(default=False),
    ) -> dict[str, Any]:
        actor = request.headers.get("X-PHM-Device", "").strip() or _client_ip(request) or "field-mobile"
        return _create_incident_impl(req, include_resolved=include_resolved, default_actor=actor)

    @app.post("/api/incidents/{incident_id}/status", dependencies=[Depends(_require_lan_or_local)])
    def update_lan_incident_status(
        incident_id: str,
        req: IncidentStatusUpdateRequest,
        include_resolved: bool = Query(default=False),
    ) -> dict[str, Any]:
        return _update_incident_status_impl(incident_id, req, include_resolved=include_resolved)

    @app.post("/api/console/incidents", dependencies=[Depends(_require_local_console)])
    def console_create_incident(
        req: ManualIncidentRequest,
        include_resolved: bool = Query(default=False),
    ) -> dict[str, Any]:
        return _create_incident_impl(req, include_resolved=include_resolved, default_actor="pc-console")

    @app.get("/api/console/incidents/{incident_id}", dependencies=[Depends(_require_local_console)])
    def console_get_incident_detail(incident_id: str) -> dict[str, Any]:
        sim_url = _active_sim_url()
        target_store = sim_incident_store if sim_url else incident_store
        if sim_url:
            devices = _active_devices()
            _evaluate_sim_alerts(devices)
        else:
            evaluate_and_latch_scada_incidents(incident_store, device_configs=device_registry.list_registered())
            devices = _merged_devices()
        raw_inc = target_store.get_incident(incident_id)
        if raw_inc is None:
            raise HTTPException(status_code=404, detail="未找到指定报警记录")
        enriched = enrich_incidents_with_live_state([raw_inc], devices)[0]
        latest_point = next((d.get("latest_point") for d in devices if d.get("device_id") == raw_inc["device_id"]), None)
        linked_wo = (
            work_order_store.get_work_order(raw_inc["work_order_id"])
            if raw_inc.get("work_order_id")
            else None
        )
        device_wos = work_order_store.list_work_orders(device_id=raw_inc["device_id"], limit=30)
        return {
            "incident": enriched,
            "latest_point": latest_point,
            "linked_work_order": linked_wo,
            "device_work_orders": device_wos,
        }

    @app.post("/api/console/incidents/{incident_id}/status", dependencies=[Depends(_require_local_console)])
    def console_update_incident_status(
        incident_id: str,
        req: IncidentStatusUpdateRequest,
        include_resolved: bool = Query(default=False),
    ) -> dict[str, Any]:
        return _update_incident_status_impl(incident_id, req, include_resolved=include_resolved)

    @app.get("/api/console/work-orders", dependencies=[Depends(_require_local_console)])
    def console_list_work_orders(
        device_id: str = Query(default="", max_length=80),
        status: str = Query(default="", max_length=32),
        work_type: str = Query(default="", max_length=32),
        q: str = Query(default="", max_length=120),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        return work_order_store.list_work_orders(device_id=device_id, status=status, work_type=work_type, q=q, limit=limit)

    @app.get("/api/console/work-orders/export.csv", dependencies=[Depends(_require_local_console)])
    def console_export_work_orders_csv(device_id: str = Query(default="", max_length=80)) -> Response:
        items = work_order_store.list_work_orders(device_id=device_id, limit=500)
        csv_text = format_work_orders_csv(items)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="centripump-workorders-{stamp}.csv"'},
        )

    @app.get("/api/console/work-orders/{work_order_id}", dependencies=[Depends(_require_local_console)])
    def console_get_work_order_detail(work_order_id: str) -> dict[str, Any]:
        wo = work_order_store.get_work_order(work_order_id)
        if wo is None:
            raise HTTPException(status_code=404, detail="未找到指定维修工单")
        return wo

    @app.post("/api/console/work-orders", dependencies=[Depends(_require_local_console)])
    def console_create_work_order(req: WorkOrderCreateRequest) -> dict[str, Any]:
        created = _create_work_order_record(req, "pc-console")
        return {
            "work_order": created,
            "work_orders": work_order_store.list_work_orders(limit=200),
            "alerts": _collect_combined_alerts(include_resolved=False),
        }

    @app.post("/api/console/work-orders/{work_order_id}/complete", dependencies=[Depends(_require_local_console)])
    def console_complete_work_order(work_order_id: str, req: WorkOrderCompleteRequest) -> dict[str, Any]:
        completed = _complete_work_order_record(work_order_id, req, "pc-console")
        return {
            "work_order": completed,
            "work_orders": work_order_store.list_work_orders(limit=200),
        }

    @app.get("/api/console/archives", dependencies=[Depends(_require_local_console)])
    def console_list_archives() -> list[dict[str, Any]]:
        return _list_archive_summaries()

    @app.get("/api/console/archives/{trace_id}", dependencies=[Depends(_require_local_console)])
    def console_get_archive_detail(trace_id: str) -> dict[str, Any]:
        state, status, error = _resolve_archive(trace_id)
        return _build_archive_detail(trace_id, state, status, error)

    @app.get("/api/console/logs", dependencies=[Depends(_require_local_console)])
    def console_get_logs(
        category: str = Query(default="ALL", max_length=32),
        level: str = Query(default="ALL", max_length=16),
        q: str = Query(default="", max_length=120),
        limit: int = Query(default=100, ge=1, le=500),
        app_log_lines: int = Query(default=120, ge=10, le=500),
    ) -> dict[str, Any]:
        return {
            "audit_logs": audit_store.query(category=category, level=level, q=q, limit=limit),
            "app_log_file": str(LOG_FILE),
            "app_log_tail": tail_app_log(LOG_FILE, lines=app_log_lines),
        }

    @app.get("/api/console/logs/export.csv", dependencies=[Depends(_require_local_console)])
    def console_export_logs_csv(
        category: str = Query(default="ALL", max_length=32),
        level: str = Query(default="ALL", max_length=16),
        q: str = Query(default="", max_length=120),
    ) -> Response:
        rows = audit_store.query(category=category, level=level, q=q, limit=500)
        csv_text = format_audit_logs_csv(rows)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="centripump-audit-{stamp}.csv"'},
        )

    @app.get("/api/console/system", dependencies=[Depends(_require_local_console)])
    def console_get_system() -> dict[str, Any]:
        def _file_kb(p: Path) -> float:
            try:
                return round(p.stat().st_size / 1024.0, 1) if p.is_file() else 0.0
            except OSError:
                return 0.0

        scada_db_path = Path(settings.DATABASE_PATH)
        if not scada_db_path.is_absolute():
            scada_db_path = PROJECT_PATH / scada_db_path
        ckpt_db_path = Path(os.environ.get("PHM_CHECKPOINT_DB", str(PROJECT_PATH / "data" / "checkpoints.db")))
        return {
            "health": _build_health_snapshot(),
            "connection": _build_connection_snapshot(),
            "storage": {
                "scada_db": {"path": str(scada_db_path), "size_kb": _file_kb(scada_db_path)},
                "incidents_db": {"path": str(job_root / "incidents.db"), "size_kb": _file_kb(job_root / "incidents.db")},
                "ops_db": {"path": str(ops_db_path), "size_kb": _file_kb(ops_db_path)},
                "checkpoint_db": {"path": str(ckpt_db_path), "size_kb": _file_kb(ckpt_db_path)},
                "app_log": {"path": str(LOG_FILE), "size_kb": _file_kb(LOG_FILE)},
                "archives_count": len(list(archives_dir.glob("*.json"))) if archives_dir.is_dir() else 0,
                "work_orders_count": len(work_order_store.list_work_orders(limit=500)),
            },
            "gateway_endpoints": {
                "device_db_sync": "SQLAlchemy URL / SQLite 路径（控制台设备台账配置自动增量拉取）",
                "scada_ingest": "POST /api/scada/ingest",
                "incident_ingest": "POST /api/incidents/ingest",
                "incident_resolve": "POST /api/incidents/{incident_id}/resolve",
                "work_order_submit": "POST /api/work-orders",
                "auth_header": "X-PHM-Key: <LAN_KEY>",
            },
        }

    @app.get("/console", dependencies=[Depends(_require_local_console)])
    @app.get("/console/", dependencies=[Depends(_require_local_console)])
    def console_index() -> HTMLResponse:
        index_file = CONSOLE_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="控制台页面文件缺失")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/console/{asset_name}", dependencies=[Depends(_require_local_console)])
    def console_asset(asset_name: str) -> Response:
        allowed = {"console.css": "text/css; charset=utf-8", "console.js": "application/javascript; charset=utf-8"}
        if asset_name not in allowed:
            raise HTTPException(status_code=404, detail="控制台资源不存在")
        target = CONSOLE_DIR / asset_name
        if not target.is_file():
            raise HTTPException(status_code=404, detail="控制台资源缺失")
        return Response(content=target.read_text(encoding="utf-8"), media_type=allowed[asset_name])

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="frontend-web")

    return app
