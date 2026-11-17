import pytest

@pytest.fixture(autouse=True)
def no_remote_rewrite(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    monkeypatch.setattr(manual_agent, "rewrite_query", lambda query, **kwargs:
        QueryRewriteResult(original_query=query, sub_questions=[SubQuestion(question=query, intent="检索")]))
    # 本文件专测适配；审阅恢复和补查在 state_flow 测试中覆盖。
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda result: [])

"""组员检索结果 → 公共 State → 规程提炼的适配验收。"""
from langchain_core.documents import Document
from src.schemas.state import create_initial_state, RecommendedAction, EvidenceRef, EvidenceKind
from src.sub_agents.manual_agent import run_manual_pipeline
from src.sub_agents.manual_agent.manual_agent import AgentResult
from src.sub_agents.manual_agent.retriever import MultiRetrievalResult
from src.orchestrator import nodes


def state():
    s = create_initial_state(trace_id="rag-test", device_id="PUMP", user_query="轴承温振异常")
    s.workflow.evidence_summary = "驱动端轴承温振升高"
    return s


def result():
    return AgentResult(retrieval=MultiRetrievalResult(reranked=True, documents=[Document(
        page_content="停机隔离后核验轴承与润滑状态。", metadata={"doc_id": "manual-1", "chunk_id": "chunk-1",
        "source": "manual.md", "section_path": "轴承检查", "retrieval_score": .85, "rerank_score": .9})]))


def test_rag_maps_real_sources_and_generates_actions(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: result().retrieval)
    monkeypatch.setattr(nodes, "_structured", lambda *args: nodes.ManualSynthesis(
        mechanism="待核验轴承异常", actions=[RecommendedAction(action="停机隔离后检查轴承",
        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="manual-1#chunk-1"))]))
    out = run_manual_pipeline(state(), synthesize=lambda payload: nodes._structured(nodes.ManualSynthesis, "manual", payload))
    assert out.status == "HIT" and out.generation_status == "OK"
    assert out.evidences[0].channel == "DENSE"
    assert out.evidences[0].locator == "manual.md"
    assert out.evidences[0].rerank_score == .9
    assert out.actions


def test_rag_no_hit_does_not_fallback_to_keywords(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: MultiRetrievalResult())
    out = run_manual_pipeline(state(), synthesize=lambda payload: nodes._structured(nodes.ManualSynthesis, "manual", payload))
    assert out.status == "NO_HIT" and out.backend == "rag"
    assert not out.evidences and not out.actions


def test_rag_rejects_invented_action_source(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: result().retrieval)
    monkeypatch.setattr(nodes, "_structured", lambda *args: nodes.ManualSynthesis(
        mechanism="异常", actions=[RecommendedAction(action="检查",
        source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="fake-source"))]))
    out = run_manual_pipeline(state(), synthesize=lambda payload: nodes._structured(nodes.ManualSynthesis, "manual", payload))
    assert out.status == "HIT" and out.generation_status == "FAILED"
    assert out.evidences and not out.actions and out.degraded


def test_rag_failure_is_explicit(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    def unavailable(*args, **kwargs):
        raise ValueError("index unavailable")
    monkeypatch.setattr(manual_agent, "retrieve_multi", unavailable)
    out = run_manual_pipeline(state(), synthesize=lambda payload: nodes._structured(nodes.ManualSynthesis, "manual", payload))
    assert out.status == "FAILED" and out.error


def test_offline_rag_does_not_call_language_model(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    s = state()
    s.context.analysis_mode = "offline"
    calls = []
    def retrieve(query, **kwargs):
        calls.append(kwargs)
        return result().retrieval
    monkeypatch.setattr(manual_agent, "retrieve_multi", retrieve)
    monkeypatch.setattr(nodes, "_structured", lambda *args: (_ for _ in ()).throw(AssertionError("LLM invoked")))
    out = run_manual_pipeline(s)
    assert out.status == "HIT" and out.generation_status == "OFFLINE"
    assert calls == [{"k": 3}]


def test_reranker_explicit_sigmoid_preserves_score_contract():
    import torch
    from src.sub_agents.manual_agent.knowledge_base import KnowledgeBase
    class Scores:
        def predict(self, pairs, activation_fn=None):
            assert activation_fn is not None
            return activation_fn(torch.tensor([-2.0, 2.0])).numpy()
    kb = KnowledgeBase(embedding=object())
    kb._reranker = Scores()
    docs = [Document(page_content="first"), Document(page_content="second")]
    ranked = kb.rerank("query", docs)
    assert ranked[0].page_content == "second"
    assert all(0 <= doc.metadata["rerank_score"] <= 1 for doc in ranked)
    assert "rerank_score" not in docs[0].metadata
