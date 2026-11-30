"""向量 RAG 子图到公共 ManualState 的适配。"""

import re

from langgraph.errors import GraphBubbleUp

from src.schemas.state import (
    DiagnosisState,
    EvidenceKind,
    EvidenceRef,
    ManualEvidence,
    ManualState,
    ManualSynthesis,
)
from src.utils.llm_errors import FatalSystemError, raise_if_fatal


def build_manual_query_and_history(state: DiagnosisState) -> tuple[str, str]:
    """从主图状态构造干净的自然语言检索输入与前序对话摘要（剔除生 JSON 与空模态占位噪音）。"""
    raw_user = (state.context.user_query or "").strip()
    user_q = re.split(r"\n?\[附件\s+[^\]]+\]", raw_user, maxsplit=1)[0].strip()
    if not user_q:
        user_q = (state.engineer_text.summary or "").strip()

    clues: list[str] = []
    if state.data.quality.status in ("OK", "PARTIAL"):
        if state.data.threshold_flags:
            clues.append("触发阈值规则：" + "、".join(state.data.threshold_flags[:6]))
        if state.data.descriptions:
            clues.append(state.data.descriptions[0].description[:160])

    if state.vision.findings:
        vis_hits = "；".join(
            f"{(f.location or '').strip()}{f.defect_type}".strip()
            for f in state.vision.findings[:3]
        )
        if vis_hits:
            clues.append("视觉检出缺陷：" + vis_hits)
    elif state.vision.status == "NO_DEFECT" and state.vision.summary.strip():
        first_vis = next(
            (
                ln.strip()
                for ln in state.vision.summary.splitlines()
                if ln.strip() and not ln.strip().startswith("[图") and not ln.strip().startswith("未核验汇总")
            ),
            "",
        )
        if first_vis:
            clues.append("现场画面：" + first_vis[:120])

    ev_sum = (state.workflow.evidence_summary or "").strip()
    if ev_sum and not ev_sum.startswith("{") and ev_sum not in user_q:
        clues.append(ev_sum[:200])

    parts = ([user_q[:300]] if user_q else []) + clues
    query = "\n".join(p for p in parts if p).strip() or raw_user

    history_lines: list[str] = []
    for turn in state.session.turns[-2:]:
        eng = (turn.engineer_input or "").strip()
        rep = (turn.assistant_reply or "").strip()
        if eng or rep:
            history_lines.append(
                f"第{turn.turn_index}轮提问：{eng[:160]}\n第{turn.turn_index}轮结论：{rep[:240]}"
            )
    return query, "\n".join(history_lines)


def run_manual_pipeline(state: DiagnosisState, *, synthesize=None) -> ManualState:
    """主图边界：仅提取干净查询文本、前序对话摘要与审计身份传给私有 RAG 子图。"""
    query, history = build_manual_query_and_history(state)
    try:
        from .manual_agent import run

        result = run(
            query,
            history=history or None,
            trace_id=state.context.trace_id,
            evidence_summary=state.workflow.evidence_summary,
            include_synthesis=True,
            synthesize=synthesize,
        )
        if result.manual is None:
            raise ValueError("子图未返回 ManualState")
        return ManualState.model_validate(result.manual.model_dump())
    except (GraphBubbleUp, FatalSystemError):
        raise
    except Exception as exc:
        raise_if_fatal(exc)
        return ManualState(
            status="FAILED",
            generation_status="SKIPPED",
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


MAX_MANUAL_EVIDENCES = 4


def adapt_manual_result(result, *, query: str, evidence_summary: str, synthesize=None) -> ManualState:
    """子图最终提炼阶段：检索契约 → 公共 ManualState（默认仅透传 Top-4 原文片段，不再独立调用大模型总结）。"""
    try:
        from .knowledge_base import EMBEDDING_MODEL_DIR, RERANKER_MODEL_DIR

        base = dict(
            query=query,
            sub_questions=result.sub_questions,
            refused_queries=result.refused_queries,
            retrieval_rounds=result.retrieval_rounds,
            reranked=result.retrieval.reranked,
            reviewed=result.reviewed,
            embedding_model=EMBEDDING_MODEL_DIR or "",
            reranker_model=(RERANKER_MODEL_DIR or "") if result.retrieval.reranked else "",
            degraded=(
                result.degraded
                or bool(result.supplement_error)
                or bool(result.refused_queries)
                or not result.retrieval.reranked
                or bool(result.review and not result.review.reviewed)
            ),
        )
        if result.error:
            return ManualState(
                status="FAILED",
                generation_status="SKIPPED",
                error="RAG 检索失败：" + result.error[:300],
                **base,
            )

        evidences = []
        for doc in list(result.documents or [])[:MAX_MANUAL_EVIDENCES]:
            meta = doc.metadata
            if not meta.get("doc_id") or not meta.get("chunk_id"):
                raise ValueError("RAG 片段缺少稳定的 doc_id/chunk_id")
            locator = str(meta.get("source", ""))
            if meta.get("page") is not None:
                locator += f" · page {meta['page']}"
            if meta.get("sheet_name"):
                locator += f" · sheet {meta['sheet_name']}"
            evidences.append(
                ManualEvidence(
                    doc_id=str(meta["doc_id"]),
                    chunk_id=str(meta["chunk_id"]),
                    section=str(meta.get("section_path", "")),
                    page=int(meta.get("page", 0) or 0),
                    quote=doc.page_content[:1000],
                    score=float(meta.get("retrieval_score", 0)),
                    channel="DENSE",
                    locator=locator,
                    rerank_score=meta.get("rerank_score"),
                )
            )
        if not evidences:
            return ManualState(
                status="NO_HIT",
                generation_status="SKIPPED",
                error="向量检索无相关片段或所有查询低置信拒答",
                **base,
            )

        manual = ManualState(
            status="HIT",
            evidences=evidences,
            generation_status="SKIPPED",
            **base,
        )
        if synthesize is None:
            return manual

        try:
            payload = {
                "evidence_summary": evidence_summary[:1000],
                "documents": [
                    {
                        "doc_id": e.doc_id,
                        "chunk_id": e.chunk_id,
                        "section": e.section,
                        "locator": e.locator,
                        "quote": e.quote[:500],
                    }
                    for e in evidences
                ],
                "allowed_refs": [
                    dict(kind="MANUAL", id=f"{e.doc_id}#{e.chunk_id}", locator=e.locator)
                    for e in evidences
                ],
            }
            synthesis = synthesize(payload)

            allowed = {f"{e.doc_id}#{e.chunk_id}" for e in evidences}
            for item in synthesis.actions + synthesis.requirements:
                if item.source_ref.kind != EvidenceKind.MANUAL or item.source_ref.id not in allowed:
                    raise ValueError("规程生成引用了未召回的手册")
                evidence = next(e for e in evidences if f"{e.doc_id}#{e.chunk_id}" == item.source_ref.id)
                item.source_ref = EvidenceRef(
                    kind=EvidenceKind.MANUAL,
                    id=item.source_ref.id,
                    locator=evidence.locator or evidence.section,
                )
            return manual.model_copy(
                update={
                    "mechanism": synthesis.mechanism,
                    "requirements": synthesis.requirements,
                    "actions": synthesis.actions,
                    "generation_status": "OK",
                }
            )
        except (GraphBubbleUp, FatalSystemError):
            raise
        except Exception as exc:
            raise_if_fatal(exc)
            return manual.model_copy(
                update={
                    "generation_status": "FAILED",
                    "degraded": True,
                    "error": "规程提炼失败：" + type(exc).__name__,
                }
            )
    except (GraphBubbleUp, FatalSystemError):
        raise
    except Exception as exc:
        raise_if_fatal(exc)
        return ManualState(
            status="FAILED",
            generation_status="SKIPPED",
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )
