"""诊断图的唯一运行入口。

调用方创建 trace_id；这里校验身份并注入日志上下文。
"""

from __future__ import annotations

from typing import Any

from src.core.logger import get_logger, invoke_graph, log_context
from src.orchestrator.graph import diagnosis_graph
from src.schemas.state import DiagnosisState


logger = get_logger(__name__)


def run_diagnosis(state: DiagnosisState, *, trace_id: str | None = None,
                  report_path: str | None = None) -> Any:
    """运行一次诊断，默认令 LangGraph thread_id 与 trace_id 相同。"""

    resolved_trace_id = trace_id or state.context.trace_id
    if state.context.trace_id != resolved_trace_id:
        raise ValueError("state.context.trace_id 与入口 trace_id 必须一致")

    with log_context(
        trace_id=resolved_trace_id, thread_id=resolved_trace_id, graph_name="diagnosis"
    ):
        logger.info("提交诊断任务")
        try:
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
        # 正式诊断记录独立于可清理的工作流 checkpoint。
        from src.utils.execution_store import save_artifact
        final_state = DiagnosisState.model_validate(result)
        save_artifact(resolved_trace_id, resolved_trace_id, "diagnosis", "archive", "final_state",
                      final_state.model_dump(mode="json"))
        if report_path:
            from src.schemas.report import write_diagnosis_report
            write_diagnosis_report(DiagnosisState.model_validate(result), report_path)
        logger.info("诊断任务完成")
        return result


_NO_RESUME_VALUE = object()


def resume_diagnosis(trace_id: str, *, resume_value=_NO_RESUME_VALUE, report_path: str | None = None):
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
    if report_path:
        from src.schemas.report import write_diagnosis_report
        write_diagnosis_report(final, report_path)
    return result
