"""检索子图结果 → 公共 ManualState → 大模型规程提炼适配契约测试。"""

from langchain_core.documents import Document
import pytest

from src.orchestrator import nodes
from src.schemas.state import EvidenceKind, EvidenceRef, RecommendedAction, create_initial_state
from src.sub_agents.manual_agent import run_manual_pipeline
from src.sub_agents.manual_agent.manual_agent import AgentResult
from src.sub_agents.manual_agent.retriever import MultiRetrievalResult


@pytest.fixture(autouse=True)
def no_remote_rewrite(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult

    monkeypatch.setattr(
        manual_agent,
        "rewrite_query",
        lambda query, **kwargs: QueryRewriteResult(
            original_query=query,
            sub_questions=[SubQuestion(question=query, intent="检索")],
        ),
    )
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda result: [])


def state():
    s = create_initial_state(trace_id="rag-test", device_id="PUMP", user_query="轴承温振异常")
    s.workflow.evidence_summary = "驱动端轴承温振升高"
    return s


def result():
    return AgentResult(
        retrieval=MultiRetrievalResult(
            reranked=True,
            documents=[
                Document(
                    page_content="停机隔离后核验轴承与润滑状态。",
                    metadata={
                        "doc_id": "manual-1",
                        "chunk_id": "chunk-1",
                        "source": "manual.md",
                        "section_path": "轴承检查",
                        "retrieval_score": 0.85,
                        "rerank_score": 0.9,
                    },
                )
            ],
        )
    )


def test_rag_maps_real_sources_and_generates_actions(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent

    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: result().retrieval)
    out = run_manual_pipeline(state())
    assert out.status == "HIT" and out.generation_status == "SKIPPED"
    assert out.evidences[0].channel == "DENSE"
    assert out.evidences[0].locator == "manual.md"
    assert out.evidences[0].rerank_score == 0.9
    assert not out.actions

    monkeypatch.setattr(
        nodes,
        "_structured",
        lambda *args: nodes.ManualSynthesis(
            mechanism="待核验轴承异常",
            actions=[
                RecommendedAction(
                    action="停机隔离后检查轴承",
                    source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="manual-1#chunk-1"),
                )
            ],
        ),
    )
    out_with_cb = run_manual_pipeline(state(), synthesize=lambda payload: nodes._structured(nodes.ManualSynthesis, "manual", payload))
    assert out_with_cb.status == "HIT" and out_with_cb.generation_status == "OK"
    assert out_with_cb.actions


def test_rag_no_hit_returns_explicit_no_hit(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent

    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: MultiRetrievalResult())
    out = run_manual_pipeline(state(), synthesize=lambda payload: nodes._structured(nodes.ManualSynthesis, "manual", payload))
    assert out.status == "NO_HIT"
    assert not out.evidences and not out.actions


def test_rag_rejects_invented_action_source(monkeypatch):
    from src.sub_agents.manual_agent import manual_agent

    monkeypatch.setattr(manual_agent, "retrieve_multi", lambda *args, **kwargs: result().retrieval)
    monkeypatch.setattr(
        nodes,
        "_structured",
        lambda *args: nodes.ManualSynthesis(
            mechanism="异常",
            actions=[
                RecommendedAction(
                    action="检查",
                    source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="fake-source"),
                )
            ],
        ),
    )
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


def test_resolve_device_and_compact_synthesis_payload(monkeypatch):
    from src.sub_agents.manual_agent import knowledge_base as kb_mod
    from src.sub_agents.manual_agent import manual_agent

    monkeypatch.setenv("EMBEDDING_DEVICE", "cpu")
    assert kb_mod._resolve_device("EMBEDDING_DEVICE") == "cpu"

    docs = [
        Document(
            page_content="排查步骤内容" * 120,
            metadata={
                "doc_id": f"doc-{i}",
                "chunk_id": f"chunk-{i}",
                "source": "manual.md",
                "section_path": f"节{i}",
                "retrieval_score": 0.85,
                "rerank_score": 0.9 - i * 0.05,
            },
        )
        for i in range(6)
    ]
    monkeypatch.setattr(
        manual_agent,
        "retrieve_multi",
        lambda *args, **kwargs: MultiRetrievalResult(reranked=True, documents=docs),
    )

    out_direct = run_manual_pipeline(state())
    assert out_direct.status == "HIT" and out_direct.generation_status == "SKIPPED"
    assert len(out_direct.evidences) == 4
    assert [e.chunk_id for e in out_direct.evidences] == ["chunk-0", "chunk-1", "chunk-2", "chunk-3"]

    seen_payload: dict = {}

    def fake_synth(payload):
        seen_payload.update(payload)
        return nodes.ManualSynthesis(
            mechanism="紧凑摘要",
            actions=[
                RecommendedAction(
                    action="停机隔离核查",
                    source_ref=EvidenceRef(kind=EvidenceKind.MANUAL, id="doc-0#chunk-0"),
                )
            ],
        )

    out = run_manual_pipeline(state(), synthesize=fake_synth)
    assert out.status == "HIT" and out.generation_status == "OK"
    assert len(out.evidences) == 4
    assert len(seen_payload["documents"]) == 4
    assert all(len(d["quote"]) <= 500 for d in seen_payload["documents"])


def test_clean_manual_query_excludes_raw_json_and_injects_turn_history():
    from src.schemas.state import ConversationTurn, DataQuality, DataState, VisionState
    from src.sub_agents.manual_agent import build_manual_query_and_history

    s = create_initial_state(trace_id="clean-q-01", device_id="PUMP-01", user_query="那它的紧固扭矩是多少？")
    s.engineer_text = nodes.engineer_text_node(s)["engineer_text"]
    s.data = DataState(quality=DataQuality(status="EMPTY", total_points=0))
    s.vision = VisionState(status="NO_IMAGE", summary="无图片：未提供现场图片，跳过视觉分析")
    s.workflow = nodes.evidence_merge_node(s)["workflow"]

    q1, h1 = build_manual_query_and_history(s)
    assert "{" not in q1
    assert "无图片" not in q1
    assert "EMPTY" not in q1
    assert "紧固扭矩" in q1
    assert h1 == ""

    s.session = s.session.model_copy(
        update={
            "turn_count": 1,
            "turns": [
                ConversationTurn(
                    turn_index=1,
                    created_at="2026-11-28T10:00:00",
                    engineer_input="IS100-80-160 机械密封压盖微渗怎么处理？",
                    assistant_reply="请先停机泄压，检查机械密封压盖螺栓与 EPDM 密封圈。",
                )
            ],
        }
    )
    q2, h2 = build_manual_query_and_history(s)
    assert "紧固扭矩" in q2
    assert "机械密封压盖" in h2
    assert "第1轮提问" in h2


def test_assess_retrieval_skips_llm_review_on_clear_offtopic_but_reviews_borderline():
    from src.sub_agents.manual_agent.knowledge_base import RetrievalReport
    from src.sub_agents.manual_agent.manual_review import assess_retrieval

    # 明显跨界闲聊（最高余弦 0.31 < 0.42）：直接返回空列表跳过 review 大模型
    offtopic = MultiRetrievalResult(
        queries=["今天天气怎么样"],
        refused_queries=["今天天气怎么样"],
        documents=[],
        reports=[RetrievalReport(query="今天天气怎么样", returned=8, top1=0.31, low_confidence=True)],
    )
    assert assess_retrieval(offtopic) == []

    # 近邻擦边提问（最高余弦 0.46 落在 [0.42, 0.50)）：仍触发送审允许换词补查
    borderline = MultiRetrievalResult(
        queries=["水封盘根漏水怎么压"],
        refused_queries=["水封盘根漏水怎么压"],
        documents=[],
        reports=[RetrievalReport(query="水封盘根漏水怎么压", returned=8, top1=0.46, low_confidence=True)],
    )
    assert "all_refused" in assess_retrieval(borderline)
