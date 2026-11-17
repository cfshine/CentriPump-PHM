"""组员 RAG 的私有阶段图：重写、检索、审阅、补查、整理和可选规程提炼。

复用 query_rewrite / retriever / manual_review 算法。内部仅保存可序列化结果和业务证据引用，
子图 checkpointer=None 继承主图；回调只放 Runtime context。公开 run/answer_context 接口保留。
"""

import time
from dataclasses import dataclass
from uuid import uuid4
from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime
from langgraph.errors import GraphBubbleUp
from src.schemas.state import (ManualState, ManualRequest, ManualAgentInput, ManualAgentOutput, ManualAgentState, node_output)
from src.utils.execution_store import save_artifact, load_artifact, stage_record, invocation_id as make_invocation_id

from typing import List, Optional

from pydantic import BaseModel, Field

from .manual_llm import DEFAULT_MAX_SUB_QUESTIONS
from .manual_review import (
    ReviewDecision,
    assess_retrieval,
    review_note,
    review_retrieval,
)
from .query_rewrite import (
    QueryRewriteResult,
    format_sub_questions,
    rewrite_query,
)
from .retriever import (
    DEFAULT_TOP_K_PER_QUERY,
    MultiRetrievalResult,
    format_multi_result,
    merge_rounds,
    retrieve_multi,
)

# 重写失败（模型没配 / 调用失败）时的提示：链路已经降级成「按原查询检索」，
# 结果仍然可用，所以只要一句能读懂的话，不要把整段异常塞进 LLM 的上下文。
MAX_ERROR_CHARS = 60

# 检索轮数上限（含首轮）。第二轮已经是**基于真实召回反馈**的调整，比第一轮有信息；
# 若还没覆盖，说明知识库里大概率真的没有那部分内容——再拆只是换个说法查同一片语义空间，
# 收益递减而成本（1 次 LLM + 1 批重排）线性增长。此时正确的动作是如实告诉用户缺什么
# （`ReviewDecision.missing` 正好能带出去），而不是继续烧调用。
MAX_RETRIEVAL_ROUNDS = 2


class AgentResult(BaseModel):
    """一次智能体调用的完整结果。

    `context` 是给 LLM 读的文本，`rewrite` / `retrieval` 是给程序看的结构化数据——
    两者都在，因为下游既要「把文本塞进提示词」，也可能要「拿分数和出处做展示 / 评估」。
    只留文本会逼调用方去解析字符串，只留结构会逼调用方自己拼文本。

    `error` 非空表示这一步没走通（查询为空 / 检索失败）；`rewrite.degraded` 单独看——
    重写降级不算整体失败，检索照常进行，只是召回面变窄。

    `review` 为 `None` 表示**规则判定充足、根本没送审**（期望的多数情况）；非 `None` 时
    用 `review.reviewed` 区分「模型给了结论」与「审阅不可用降级」。`retrieval_rounds`
    是实际跑了几轮（1 或 2），可直接用来观察二次检索的触发率。
    """

    query: str = ""
    rewrite: QueryRewriteResult = Field(default_factory=QueryRewriteResult)
    retrieval: MultiRetrievalResult = Field(default_factory=MultiRetrievalResult)
    review: Optional[ReviewDecision] = None
    retrieval_rounds: int = 1
    context: str = ""
    error: str = ""
    elapsed_ms: float = 0.0
    supplement_error: str = ""
    manual: ManualState | None = None

    @property
    def sub_questions(self) -> List[str]:
        return self.rewrite.questions

    @property
    def documents(self) -> list:
        return self.retrieval.documents

    @property
    def refused_queries(self) -> List[str]:
        """知识库里没有相关内容的那些子问题——可直接用来告诉用户「哪部分答不了」。"""
        return list(self.retrieval.refused_queries)

    @property
    def degraded(self) -> bool:
        """重写是否降级（降级后仍是一次正常检索，只是 query 没被拆开）。"""
        return self.rewrite.degraded

    @property
    def reviewed(self) -> bool:
        """这次有没有拿到模型的有效审阅结论（规则判定充足 / 没送审都为 False）。"""
        return self.review is not None and self.review.reviewed

    def summary(self) -> str:
        """一行摘要，便于打日志。"""
        parts = [
            f"原查询「{self.query[:20]}」",
            f"重写 {self.rewrite.summary()}",
            f"检索 {self.retrieval.summary()}（{self.retrieval_rounds} 轮）",
        ]
        if self.review is not None:
            parts.append(f"审阅 {self.review.summary()}")
        parts.append(f"总耗时 {self.elapsed_ms:.0f}ms")
        if self.error:
            parts.append(f"⚠️ {self.error}")
        return " | ".join(parts)


def _brief(error: str, limit: int = MAX_ERROR_CHARS) -> str:
    """截短失败原因：完整异常已经由 `[WARN]` 打到日志里，喂给 LLM 的上下文不该再塞一份。"""
    error = (error or "").strip()
    return error if len(error) <= limit else error[:limit] + "…"


@dataclass
class ManualRuntime:
    synthesize: object = None


def _retrieval(state):
    if not state.retrieval_ref:
        return MultiRetrievalResult()
    return MultiRetrievalResult.model_validate(load_artifact(state.retrieval_ref, trace_id=state.request.trace_id))


def _result(state):
    return AgentResult(query=state.request.query,
        rewrite=QueryRewriteResult.model_validate(state.rewrite) if state.rewrite else QueryRewriteResult(),
        retrieval=_retrieval(state),
        review=ReviewDecision.model_validate(state.review) if state.review else None,
        retrieval_rounds=state.retrieval_rounds, context=state.context, error=state.error,
        supplement_error=state.supplement_error, manual=state.manual)


@node_output("rag_rewrite")
def rewrite_node(state: ManualAgentState) -> dict:
    req = state.request.model_copy(update={"invocation_id": make_invocation_id(state.request.trace_id, "manual")})
    with stage_record(req.trace_id, req.invocation_id, "manual", "rewrite") as event:
        if not req.query.strip():
            event["status"] = "FAILED"
            return {"request": req, "error": "查询为空"}
        if req.use_rewrite:
            rewrite = rewrite_query(req.query, history=req.history, max_sub_questions=req.max_sub_questions)
        else:
            from .manual_llm import SubQuestion
            rewrite = QueryRewriteResult(original_query=req.query,
                sub_questions=[SubQuestion(question=req.query, intent="显式直接向量检索")])
            event["status"] = "SKIPPED"
        if rewrite.degraded:
            event.update(status="DEGRADED", error=rewrite.error)
        event["artifact_id"] = save_artifact(req.trace_id, req.invocation_id, "manual", "rewrite", "queries", rewrite.model_dump(mode="json"))
        return {"request": req, "rewrite": rewrite.model_dump(mode="json")}


@node_output("rag_retrieve")
def retrieve_node(state: ManualAgentState) -> dict:
    req = state.request
    with stage_record(req.trace_id, req.invocation_id, "manual", "retrieve") as event:
        if state.error:
            event["status"] = "SKIPPED"
            return {}
        try:
            rewrite = QueryRewriteResult.model_validate(state.rewrite)
            retrieval = retrieve_multi(rewrite.questions, k=req.top_k)
            ref = save_artifact(req.trace_id, req.invocation_id, "manual", "retrieve", "retrieval", retrieval.model_dump(mode="json"))
            event.update(artifact_id=ref, refused_queries=retrieval.refused_queries, reranked=retrieval.reranked)
            if retrieval.refused_queries or not retrieval.reranked:
                event["status"] = "DEGRADED"
            return {"retrieval_ref": ref, "retrieval_rounds": 1}
        except GraphBubbleUp:
            raise
        except Exception as exc:
            event.update(status="FAILED", error_type=type(exc).__name__)
            return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}


@node_output("rag_review")
def review_node(state: ManualAgentState) -> dict:
    req = state.request
    with stage_record(req.trace_id, req.invocation_id, "manual", "review") as event:
        if state.error or not req.use_review:
            event["status"] = "SKIPPED"
            return {}
        hits = assess_retrieval(_retrieval(state))
        if not hits:
            event["status"] = "SKIPPED"
            return {"review_hits": []}
        review = review_retrieval(req.query, QueryRewriteResult.model_validate(state.rewrite).questions, _retrieval(state), hits)
        event.update(rule_hits=hits, reviewed=review.reviewed)
        if review.error:
            event.update(status="DEGRADED", error=review.error)
        return {"review": review.model_dump(mode="json"), "review_hits": hits}


@node_output("rag_supplement")
def supplement_node(state: ManualAgentState) -> dict:
    req = state.request
    with stage_record(req.trace_id, req.invocation_id, "manual", "supplement") as event:
        review = ReviewDecision.model_validate(state.review) if state.review else None
        if state.error or review is None or not review.retry_worthy:
            event["status"] = "SKIPPED"
            return {}
        try:
            extra = retrieve_multi(review.next_queries, k=req.top_k)
            merged = merge_rounds(_retrieval(state), extra)
            ref = save_artifact(req.trace_id, req.invocation_id, "manual", "supplement", "retrieval", merged.model_dump(mode="json"))
            event["artifact_id"] = ref
            return {"retrieval_ref": ref, "retrieval_rounds": 2}
        except GraphBubbleUp:
            raise
        except Exception as exc:
            event.update(status="DEGRADED", error_type=type(exc).__name__)
            return {"supplement_error": f"{type(exc).__name__}: {str(exc)[:200]}"}


@node_output("rag_finalize")
def finalize_node(state: ManualAgentState) -> dict:
    req = state.request
    with stage_record(req.trace_id, req.invocation_id, "manual", "finalize") as event:
        result = _result(state)
        text = (f"检索失败：{state.error}" if state.error else format_multi_result(result.retrieval) + review_note(result.review))
        return {"context": text}


@node_output("rag_synthesize")
def synthesize_node(state: ManualAgentState, runtime: Runtime[ManualRuntime]) -> dict:
    req = state.request
    with stage_record(req.trace_id, req.invocation_id, "manual", "synthesize") as event:
        if not req.include_synthesis:
            event["status"] = "SKIPPED"
            return {}
        from . import adapt_manual_result
        manual = adapt_manual_result(_result(state), query=req.query, evidence_summary=req.evidence_summary,
            online=req.analysis_mode == "online", synthesize=runtime.context.synthesize)
        manual = manual.model_copy(update={"retrieval_artifact_id": state.retrieval_ref})
        event.update(manual_status=manual.status, generation_status=manual.generation_status)
        if manual.status == "FAILED" or manual.generation_status == "FAILED":
            event["status"] = "FAILED"
        elif manual.degraded:
            event["status"] = "DEGRADED"
        return {"manual": manual}


def build_manual_agent_graph():
    builder = StateGraph(ManualAgentState, input_schema=ManualAgentInput,
                         output_schema=ManualAgentOutput, context_schema=ManualRuntime)
    phases = [("rewrite", rewrite_node), ("retrieve", retrieve_node), ("review", review_node),
              ("supplement", supplement_node), ("finalize", finalize_node), ("synthesize", synthesize_node)]
    previous = START
    for name, fn in phases:
        builder.add_node(name, fn)
        builder.add_edge(previous, name)
        previous = name
    builder.add_edge(previous, END)
    return builder.compile(checkpointer=None)


manual_agent_graph = build_manual_agent_graph()


def run(query: str, history=None, max_sub_questions=DEFAULT_MAX_SUB_QUESTIONS,
        top_k=DEFAULT_TOP_K_PER_QUERY, use_review=True, use_rewrite=True, *,
        trace_id=None, evidence_summary="", analysis_mode="online", include_synthesis=False, synthesize=None) -> AgentResult:
    started = time.perf_counter()
    trace_id = trace_id or f"rag-{uuid4().hex}"
    request = ManualRequest(trace_id=trace_id, invocation_id=make_invocation_id(trace_id, "manual"),
        query=query.strip(), history=history or "", max_sub_questions=max(1, min(max_sub_questions, 8)),
        top_k=max(1, min(top_k, 20)), use_review=use_review, use_rewrite=use_rewrite,
        evidence_summary=evidence_summary, analysis_mode=analysis_mode, include_synthesis=include_synthesis)
    out = manual_agent_graph.invoke({"request": request}, context=ManualRuntime(synthesize=synthesize))
    output = ManualAgentOutput.model_validate(out)
    private = ManualAgentState(request=request, **output.model_dump())
    result = _result(private)
    result.elapsed_ms = (time.perf_counter() - started) * 1000
    return result


def answer_context(
    query: str,
    history: Optional[str] = None,
    max_sub_questions: int = DEFAULT_MAX_SUB_QUESTIONS,
    top_k: int = DEFAULT_TOP_K_PER_QUERY,
    use_review: bool = True,
) -> str:
    """只要给 LLM 读的那段上下文文本（重写情况、片段、审阅结论都已在其中）。"""
    return run(
        query,
        history=history,
        max_sub_questions=max_sub_questions,
        top_k=top_k,
        use_review=use_review,
    ).context


# =====================================================================
# 保留的扩展方向：会话历史管理、并行检索与缓存。
# 查询重写、向量召回、重排、审阅/补查均已实现；答案提炼由主图适配层负责。


if __name__ == "__main__":
    demo_query = (
        "HCP-80-50-200A 泵组运行时噪声大、振动也超标，还报了警，"
        "该怎么排查？平时维护要注意什么？"
    )
    demo_result = run(demo_query)
    print(format_sub_questions(demo_result.rewrite))
    print()
    print(demo_result.summary())
    print()
    print(demo_result.context)
