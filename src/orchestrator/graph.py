"""CentriPump-PHM 主诊断与多轮排障图拓扑（Schema 5.0）。

十一节点拓扑（安全校验紧跟时序数据模块运行，单纯报告最紧急遥测指标）：
    START → start_node → [engineer_text | (data → safety_notice) | vision]
          → evidence_merge → manual → [reasoner] → assistant_reply → rule_reviewer → archiver → END

契约边界：
1. 三路感知分支并行执行；``safety_notice`` 紧接 ``data`` 之后只评估时序紧急指标，无时间窗时直接跳过而不阻断纯问答流程。
2. 进程级复用编译后的 ``diagnosis_graph`` 与 ``SqliteSaver``；``trace_id`` 由入口传入并与 ``thread_id`` 对齐。
3. 同一 ``trace_id`` 支持多轮追问重入（复用已有状态或仅重跑变更模态），末节点 ``archiver`` 仅做结构化存档与指纹计算，不生成报告文本。
"""

import os
from pathlib import Path
import sqlite3
from typing import Literal

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from src.core.logger import setup_logging
from src.orchestrator.nodes import (
    archiver_node,
    assistant_reply_node,
    data_node,
    engineer_text_node,
    evidence_merge_node,
    manual_node,
    reasoner_node,
    rule_reviewer_node,
    safety_notice_node,
    start_node,
    vision_node,
)
from src.schemas.state import DiagnosisState, get_checkpoint_serde

CHECKPOINT_DB = Path(os.getenv("PHM_CHECKPOINT_DB", "data/checkpoints.db"))


def route_after_manual(state: DiagnosisState) -> Literal["reasoner", "assistant_reply"]:
    """检索完成后条件分流：仅当尚无归因且具备可用时序测量或视觉检出缺陷时才进入综合归因，否则直达答复生成。"""
    if state.reasoning.proposal is not None:
        return "assistant_reply"
    has_scada = state.data.quality.status in ("OK", "PARTIAL")
    has_defect = state.vision.status == "DEFECT_FOUND"
    if has_scada or has_defect:
        return "reasoner"
    return "assistant_reply"


def build_diagnosis_graph():
    """构建并编译绑定 SQLite Checkpoint 的主诊断图。"""
    setup_logging()
    CHECKPOINT_DB.parent.mkdir(parents=True, exist_ok=True)

    graph = StateGraph(DiagnosisState)
    graph.add_node("start_node", start_node)
    graph.add_node("engineer_text", engineer_text_node)
    graph.add_node("data", data_node)
    graph.add_node("safety_notice", safety_notice_node)
    graph.add_node("vision", vision_node)
    graph.add_node("evidence_merge", evidence_merge_node)
    graph.add_node("manual", manual_node)
    graph.add_node("reasoner", reasoner_node)
    graph.add_node("assistant_reply", assistant_reply_node)
    graph.add_node("rule_reviewer", rule_reviewer_node)
    graph.add_node("archiver", archiver_node)

    graph.add_edge(START, "start_node")
    graph.add_edge("start_node", "engineer_text")
    graph.add_edge("start_node", "data")
    graph.add_edge("data", "safety_notice")
    graph.add_edge("start_node", "vision")
    graph.add_edge(["engineer_text", "safety_notice", "vision"], "evidence_merge")
    graph.add_edge("evidence_merge", "manual")
    graph.add_conditional_edges(
        "manual",
        route_after_manual,
        {
            "reasoner": "reasoner",
            "assistant_reply": "assistant_reply",
        },
    )
    graph.add_edge("reasoner", "assistant_reply")
    graph.add_edge("assistant_reply", "rule_reviewer")
    graph.add_edge("rule_reviewer", "archiver")
    graph.add_edge("archiver", END)

    conn = sqlite3.connect(CHECKPOINT_DB, check_same_thread=False)
    checkpointer = SqliteSaver(conn, serde=get_checkpoint_serde())
    checkpointer.setup()
    return graph.compile(checkpointer=checkpointer)


diagnosis_graph = build_diagnosis_graph()
