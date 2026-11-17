"""组员 RAG 到公共 State 的适配，以及显式启用的 JSON 演示通道。"""

import json
from langgraph.errors import GraphBubbleUp
from pathlib import Path

from src.schemas.state import (
    DiagnosisState, EvidenceKind, EvidenceRef, ManualEvidence, ManualState,
    ProcedureRequirement, RecommendedAction, ManualSynthesis,
)


def retrieve_local_manual(state: DiagnosisState) -> ManualState:
    """按实际规则码/关键词检索 JSON 条款，不加载模型、不伪造向量分数。

    JSON 的 clauses 每条包含 doc_id/chunk_id/section/quote，以及匹配用的
    rule_codes/keywords 和可选 requirement/action/mechanism。
    score 表示匹配词覆盖率，channel=KEYWORD；它不是语义相似度。
    """
    path = Path(state.context.manual_uri).resolve()
    payload = json.loads(path.read_text(encoding="utf-8"))
    flags = set(state.data.threshold_flags)
    query = state.engineer_text.text + " " + (state.context.alarm_code or "")
    matches = []
    for clause in payload["clauses"]:
        terms = clause.get("rule_codes", []) + clause.get("keywords", [])
        hits = sum(term in flags or term in query for term in terms)
        if hits:
            matches.append((hits / len(terms), clause))
    matches.sort(key=lambda item: (-item[0], item[1]["chunk_id"]))
    evidences, requirements, actions, mechanisms = [], [], [], []
    for score, clause in matches[:5]:
        ref = EvidenceRef(kind=EvidenceKind.MANUAL,
                          id=f"{clause['doc_id']}#{clause['chunk_id']}",
                          locator=f"{path} · {clause['section']}")
        evidences.append(ManualEvidence(
            doc_id=clause["doc_id"], chunk_id=clause["chunk_id"],
            section=clause["section"], quote=clause["quote"],
            page=clause.get("page", 0), score=score, channel="KEYWORD", locator=f"{path} · {clause['section']}"))
        if clause.get("requirement"):
            requirements.append(ProcedureRequirement(requirement=clause["requirement"], source_ref=ref))
        if clause.get("action"):
            actions.append(RecommendedAction(action=clause["action"], priority="HIGH", source_ref=ref))
        if clause.get("mechanism"):
            mechanisms.append(clause["mechanism"])
    return ManualState(backend="keyword", generation_status="OFFLINE", status="HIT" if evidences else "NO_HIT", evidences=evidences,
                       requirements=requirements, actions=actions, mechanism="；".join(mechanisms))



def run_manual_pipeline(state: DiagnosisState, *, synthesize=None) -> ManualState:
    """主图边界：仅提取查询、模式和审计身份传给私有 RAG 子图。"""
    from langgraph.errors import GraphBubbleUp
    backend = state.context.manual_backend
    query = state.workflow.evidence_summary or state.engineer_text.summary or state.context.user_query
    try:
        if backend == "keyword":
            if not state.context.manual_uri:
                return ManualState(backend=backend, status="NO_HIT", generation_status="SKIPPED", error="未提供本地规程文件")
            return retrieve_local_manual(state)
        from .manual_agent import run
        online = state.context.analysis_mode == "online"
        result = run(query, trace_id=state.context.trace_id,
            evidence_summary=state.workflow.evidence_summary, analysis_mode=state.context.analysis_mode,
            use_rewrite=online, use_review=online, include_synthesis=True, synthesize=synthesize)
        if result.manual is None:
            raise ValueError("子图未返回 ManualState")
        return ManualState.model_validate(result.manual.model_dump())
    except GraphBubbleUp:
        raise
    except Exception as exc:
        return ManualState(backend=backend, status="FAILED", generation_status="SKIPPED", error=type(exc).__name__ + ": " + str(exc)[:200])


def adapt_manual_result(result, *, query: str, evidence_summary: str, online: bool, synthesize=None) -> ManualState:
    """子图最终提炼阶段：检索契约 → 公共 ManualState，不依赖主图状态。"""
    backend = "rag"
    try:
        from .knowledge_base import EMBEDDING_MODEL_DIR, RERANKER_MODEL_DIR
        base = dict(backend="rag", query=query, sub_questions=result.sub_questions,
                    refused_queries=result.refused_queries, retrieval_rounds=result.retrieval_rounds,
                    reranked=result.retrieval.reranked, reviewed=result.reviewed,
                    embedding_model=EMBEDDING_MODEL_DIR or "",
                    reranker_model=(RERANKER_MODEL_DIR or "") if result.retrieval.reranked else "",
                    degraded=result.degraded or bool(result.supplement_error) or bool(result.refused_queries) or not result.retrieval.reranked
                             or bool(result.review and not result.review.reviewed))
        if result.error:
            return ManualState(status="FAILED", generation_status="SKIPPED", error="RAG 检索失败：" + result.error[:300], **base)
        evidences = []
        for doc in result.documents:
            meta = doc.metadata
            if not meta.get("doc_id") or not meta.get("chunk_id"):
                raise ValueError("RAG 片段缺少稳定的 doc_id/chunk_id")
            locator = str(meta.get("source", ""))
            if meta.get("page") is not None:
                locator += f" · page {meta['page']}"
            if meta.get("sheet_name"):
                locator += f" · sheet {meta['sheet_name']}"
            evidences.append(ManualEvidence(doc_id=str(meta["doc_id"]), chunk_id=str(meta["chunk_id"]),
                section=str(meta.get("section_path", "")), page=int(meta.get("page", 0) or 0),
                quote=doc.page_content[:1200], score=float(meta.get("retrieval_score", 0)),
                channel="DENSE", locator=locator, rerank_score=meta.get("rerank_score")))
        if not evidences:
            return ManualState(status="NO_HIT", generation_status="SKIPPED", error="向量检索无相关片段或所有查询低置信拒答", **base)
        manual = ManualState(status="HIT", evidences=evidences, **base)
        if not online:
            # 离线只摘录原文中含操作语义的完整句子，不推断新动作。
            import re
            requirements = []
            for evidence in evidences:
                ref = EvidenceRef(kind=EvidenceKind.MANUAL, id=f"{evidence.doc_id}#{evidence.chunk_id}",
                                  locator=evidence.locator or evidence.section)
                for sentence in re.split(r"(?<=[。！？])", evidence.quote):
                    if any(term in sentence for term in ("应", "核验", "检查", "禁止", "不得")):
                        requirements.append(ProcedureRequirement(requirement=sentence.strip(), source_ref=ref))
            return manual.model_copy(update={"requirements": requirements, "generation_status": "OFFLINE"})
        try:
            payload = {
                "evidence_summary": evidence_summary,
                "documents": [e.model_dump() for e in evidences],
                "allowed_refs": [dict(kind="MANUAL", id=f"{e.doc_id}#{e.chunk_id}", locator=e.locator) for e in evidences],
            }
            if synthesize is None:
                from src.utils.llm_client import invoke_structured
                synthesis = invoke_structured(ManualSynthesis, "manual", payload)
            else:
                synthesis = synthesize(payload)
            allowed = {f"{e.doc_id}#{e.chunk_id}" for e in evidences}
            for item in synthesis.actions + synthesis.requirements:
                if item.source_ref.kind != EvidenceKind.MANUAL or item.source_ref.id not in allowed:
                    raise ValueError("规程生成引用了未召回的手册")
                evidence = next(e for e in evidences if f"{e.doc_id}#{e.chunk_id}" == item.source_ref.id)
                item.source_ref = EvidenceRef(kind=EvidenceKind.MANUAL, id=item.source_ref.id,
                                              locator=evidence.locator or evidence.section)
            return manual.model_copy(update={"mechanism": synthesis.mechanism,
                "requirements": synthesis.requirements, "actions": synthesis.actions, "generation_status": "OK"})
        except GraphBubbleUp:
            raise
        except Exception as exc:
            return manual.model_copy(update={"generation_status": "FAILED", "degraded": True,
                                             "error": "规程提炼失败：" + type(exc).__name__})
    except GraphBubbleUp:
        raise
    except Exception as exc:
        return ManualState(backend=backend, status="FAILED", generation_status="SKIPPED", error=type(exc).__name__ + ": " + str(exc)[:200])
