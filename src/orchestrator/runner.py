"""诊断与多轮连续排障会话存档的唯一运行入口（Schema 5.0）。

调用方创建并持有 ``trace_id``；同一 ``trace_id`` 上可通过 ``run_followup`` 反复推进多轮会话并更新结构化 JSON 存档（不再生成文本报告）。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.core.logger import get_logger, invoke_graph, log_context, stream_graph
from src.orchestrator.graph import diagnosis_graph
from src.schemas.state import (
    AlertState,
    DataState,
    DiagnosisState,
    EngineerTextState,
    ImageRef,
    ReasoningState,
    RepairStep,
)

logger = get_logger(__name__)


def write_state_archive(state: DiagnosisState, archive_path: str | Path) -> Path:
    """将完整 DiagnosisState 持久化为结构化 JSON 存档（严禁生成 Markdown 文本报告）。"""
    target = Path(archive_path).resolve()
    if target.suffix.lower() != ".json":
        target = target.with_suffix(".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return target


def run_diagnosis(
    state: DiagnosisState,
    *,
    trace_id: str | None = None,
    archive_path: str | Path | None = None,
    on_node_update: Callable[[str, Any], None] | None = None,
) -> Any:
    """运行一次诊断或新一轮问答，默认令 LangGraph thread_id 与 trace_id 相同。"""

    resolved_trace_id = trace_id or state.context.trace_id
    if state.context.trace_id != resolved_trace_id:
        raise ValueError("state.context.trace_id 与入口 trace_id 必须一致")

    with log_context(
        trace_id=resolved_trace_id, thread_id=resolved_trace_id, graph_name="diagnosis"
    ):
        logger.info("提交诊断任务（第 %d 轮）", state.session.turn_count + 1)
        try:
            if on_node_update is not None:
                result = stream_graph(
                    diagnosis_graph,
                    state,
                    trace_id=resolved_trace_id,
                    thread_id=resolved_trace_id,
                    graph_name="diagnosis",
                    on_update=on_node_update,
                )
            else:
                result = invoke_graph(
                    diagnosis_graph,
                    state,
                    trace_id=resolved_trace_id,
                    thread_id=resolved_trace_id,
                    graph_name="diagnosis",
                )
        except Exception:
            logger.exception("诊断任务失败")
            raise
        if isinstance(result, dict) and result.get("__interrupt__"):
            logger.info("诊断任务已挂起，等待恢复；暂不归档为最终结果")
            return result
        from src.utils.execution_store import save_artifact

        final_state = DiagnosisState.model_validate(result)
        save_artifact(
            resolved_trace_id,
            resolved_trace_id,
            "diagnosis",
            "archive",
            "final_state",
            final_state.model_dump(mode="json"),
        )
        if archive_path:
            write_state_archive(final_state, archive_path)
        logger.info("诊断任务完成（累计 %d 轮）", final_state.session.turn_count)
        return result


def sync_repair_steps(
    state: DiagnosisState,
    completed_step_ids: list[str] | None,
) -> DiagnosisState:
    """同步工程师勾选的维修步骤完成状态（保留已完成步骤的原时间戳）。"""
    if completed_step_ids is None:
        return state
    completed_set = set(completed_step_ids)
    now_iso = datetime.now().replace(microsecond=0).isoformat()
    updated_steps: list[RepairStep] = []
    for step in state.session.repair_steps:
        is_done = step.step_id in completed_set
        completed_at = (step.completed_at or now_iso) if is_done else ""
        updated_steps.append(
            step.model_copy(update={"completed": is_done, "completed_at": completed_at})
        )
    return state.model_copy(
        update={"session": state.session.model_copy(update={"repair_steps": updated_steps})}
    )


_FOLLOWUP_OBSERVATION_CUES: tuple[str, ...] = (
    "发现",
    "看到",
    "盘车",
    "卡死",
    "卡涩",
    "转不动",
    "磨损",
    "剥落",
    "裂纹",
    "断裂",
    "碎裂",
    "破损",
    "烧毁",
    "烧蚀",
    "焦味",
    "冒烟",
    "发黑",
    "乳化",
    "干结",
    "缺油",
    "缺脂",
    "油位",
    "泄漏",
    "渗漏",
    "漏水",
    "漏油",
    "异响",
    "摩擦声",
    "擦碰",
    "升温",
    "降温",
    "降到",
    "升到",
    "恢复正常",
    "正常了",
    "消失",
    "仍然",
    "依然",
    "实测",
    "读数",
    "MPa",
    "℃",
    "mm/s",
)


def run_followup(
    state: DiagnosisState,
    *,
    user_message: str,
    checked_step_ids: list[str] | None = None,
    start_time: str = "",
    end_time: str = "",
    new_image_refs: list[ImageRef] | None = None,
    archive_path: str | Path | None = None,
    on_node_update: Callable[[str, Any], None] | None = None,
) -> DiagnosisState:
    """在同一 ``trace_id`` 存档会话上发起新一轮连续排障问答或补传修后图片/时间窗复检。"""
    base = sync_repair_steps(state, checked_step_ids)
    msg = user_message.strip()
    new_start = start_time.strip()
    new_end = end_time.strip()
    added_images = list(new_image_refs or [])

    if not msg and not added_images and not (new_start and new_end):
        raise ValueError("追问消息、复测时间窗和现场照片至少须提供一项")

    resolved_query = msg or "已补充现场复测数据或照片，请核查最新工况与维修进展。"
    ctx_updates: dict[str, Any] = {"user_query": resolved_query}
    state_updates: dict[str, Any] = {
        "engineer_text": EngineerTextState(status="PENDING"),
        "manual": base.manual.model_copy(
            update={"status": "PENDING", "generation_status": "PENDING", "error": ""}
        ),
    }

    has_objective = (
        base.data.quality.status in ("OK", "PARTIAL")
        or base.vision.status == "DEFECT_FOUND"
    )
    if has_objective and msg and any(cue in msg for cue in _FOLLOWUP_OBSERVATION_CUES):
        state_updates["reasoning"] = ReasoningState()

    if new_start and new_end and (
        new_start != base.context.start_time or new_end != base.context.end_time
    ):
        ctx_updates["start_time"] = new_start
        ctx_updates["end_time"] = new_end
        state_updates["data"] = DataState()
        state_updates["alert"] = AlertState()
        state_updates["reasoning"] = ReasoningState()

    if added_images:
        ctx_updates["image_refs"] = list(base.context.image_refs) + added_images
        state_updates["vision"] = base.vision.model_copy(update={"status": "PENDING"})
        state_updates["reasoning"] = ReasoningState()

    next_state = base.model_copy(
        update={
            "context": base.context.model_copy(update=ctx_updates),
            **state_updates,
        }
    )
    result = run_diagnosis(
        next_state,
        trace_id=next_state.context.trace_id,
        archive_path=archive_path,
        on_node_update=on_node_update,
    )
    return DiagnosisState.model_validate(result)


_NO_RESUME_VALUE = object()


def resume_diagnosis(trace_id: str, *, resume_value=_NO_RESUME_VALUE, archive_path: str | Path | None = None):
    """同一 thread 恢复：不传值恢复失败步骤，传值恢复 interrupt。"""
    from langgraph.types import Command
    from src.core.logger import build_graph_config

    config = build_graph_config(trace_id=trace_id)
    snapshot = diagnosis_graph.get_state(config)
    if not snapshot.values or not snapshot.next:
        raise ValueError("没有可恢复的诊断任务")
    saved = DiagnosisState.model_validate(snapshot.values)
    if saved.context.trace_id != trace_id:
        raise ValueError("恢复任务身份不一致")
    payload = None if resume_value is _NO_RESUME_VALUE else Command(resume=resume_value)
    with log_context(trace_id=trace_id, thread_id=trace_id, graph_name="diagnosis"):
        result = invoke_graph(diagnosis_graph, payload, trace_id=trace_id, graph_name="diagnosis")
    if isinstance(result, dict) and result.get("__interrupt__"):
        return result
    final = DiagnosisState.model_validate(result)
    from src.utils.execution_store import save_artifact

    save_artifact(trace_id, trace_id, "diagnosis", "archive", "final_state", final.model_dump(mode="json"))
    if archive_path:
        write_state_archive(final, archive_path)
    return result
