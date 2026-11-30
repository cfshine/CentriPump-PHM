"""验证私有 State、继承持久化、恢复边界以及独立证据归档。"""

import json
import sqlite3
from types import SimpleNamespace

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError
import pytest
from sqlalchemy import select

from src.orchestrator import nodes
from src.schemas.state import (
    DataAgentState,
    DataRequest,
    DiagnosisState,
    EvidenceKind,
    EvidenceRef,
    ManualAgentState,
    ManualSynthesis,
    RecommendedAction,
    create_initial_state,
    get_checkpoint_serde,
)
from src.utils.database import get_db_session
from src.utils.execution_store import Artifact, ExecutionRecord, invoke_recorded, load_artifact


def compile_parent(fn, path, name):
    builder = StateGraph(DiagnosisState)
    builder.add_node(name, fn)
    builder.add_edge(START, name)
    builder.add_edge(name, END)
    connection = sqlite3.connect(path, check_same_thread=False)
    saver = SqliteSaver(connection, serde=get_checkpoint_serde())
    return builder.compile(checkpointer=saver), saver, connection


def input_state(trace="flow-test"):
    return create_initial_state(
        trace_id=trace,
        device_id="PUMP-DEMO-BEARING-01",
        start_time="2026-11-17T00:00:00",
        end_time="2026-11-17T00:30:00",
        user_query="轴承温振异常",
    )


def test_data_private_contract_rejects_parent_boxes():
    req = DataRequest(
        trace_id="t",
        invocation_id="i",
        device_id="p",
        start_time="2026-11-17T00:00:00",
        end_time="2026-11-17T00:30:00",
    )
    with pytest.raises(ValidationError):
        DataAgentState.model_validate({"request": req, "manual": {}})
    assert set(DataAgentState.model_fields) == {"request", "data", "raw_artifact_id", "records_count"}
    assert "vision" not in ManualAgentState.model_fields
    assert "alert" not in ManualAgentState.model_fields


def test_data_resume_does_not_repeat_fetch_or_statistics(tmp_path, monkeypatch):
    from scripts import run_demo
    from src.sub_agents.data_agent import data_nodes

    (tmp_path / "data/sample_inputs").mkdir(parents=True)
    monkeypatch.setattr(run_demo, "ROOT", tmp_path)
    csv_path = run_demo.create_case()
    state = input_state()
    state.context.telemetry_uri = str(csv_path)
    calls = {"fetch": 0, "analyze": 0, "summarize": 0}
    query, analyze = data_nodes.query_scada_telemetry, data_nodes._analyze_impl

    def fetch(*args, **kwargs):
        calls["fetch"] += 1
        return query(*args, **kwargs)

    def stats(private):
        calls["analyze"] += 1
        assert not hasattr(private, "manual")
        return analyze(private)

    def summary(private):
        calls["summarize"] += 1
        interrupt("approve-summary")
        return data_nodes._data_update(private, semantic_status="OK")

    monkeypatch.setattr(data_nodes, "query_scada_telemetry", fetch)
    monkeypatch.setattr(data_nodes, "_analyze_impl", stats)
    monkeypatch.setattr(data_nodes, "_summarize_impl", summary)
    path = str(tmp_path / "checkpoints.db")
    graph, saver, connection = compile_parent(nodes.data_node, path, "data")
    config = {"configurable": {"thread_id": state.context.trace_id}}
    first = graph.invoke(state, config, durability="sync")
    assert first["__interrupt__"]
    connection.close()

    graph, saver, connection = compile_parent(nodes.data_node, path, "data")
    final = DiagnosisState.model_validate(graph.invoke(Command(resume=True), config, durability="sync"))
    assert calls == {"fetch": 1, "analyze": 1, "summarize": 2}
    assert final.data.quality.total_points == 361
    assert load_artifact(final.data.telemetry_ref.artifact_id, trace_id=state.context.trace_id)
    snapshots = list(saver.list(config))
    children = [cp for cp in snapshots if cp.config["configurable"].get("checkpoint_ns")]
    assert children
    for cp in children:
        values = cp.checkpoint["channel_values"]
        assert not {"context", "manual", "reasoning", "alert", "session", "vision"} & set(values)
    with get_db_session() as session:
        events = session.scalars(select(ExecutionRecord).where(ExecutionRecord.trace_id == state.context.trace_id)).all()
        assert len({event.invocation_id for event in events}) == 1
        assert any(event.status == "INTERRUPTED" for event in events)
    connection.execute("DELETE FROM checkpoints")
    connection.commit()
    assert len(load_artifact(final.data.telemetry_ref.artifact_id)) == 361
    connection.close()


def test_rag_resume_keeps_retrieval_and_supplement(tmp_path, monkeypatch):
    from langchain_core.documents import Document
    from src.sub_agents.manual_agent import manual_agent
    from src.sub_agents.manual_agent.manual_llm import SubQuestion
    from src.sub_agents.manual_agent.manual_review import ReviewDecision
    from src.sub_agents.manual_agent.query_rewrite import QueryRewriteResult
    from src.sub_agents.manual_agent.retriever import MultiRetrievalResult

    counts = {"rewrite": 0, "retrieve": 0, "review": 0, "synthesize": 0}

    def rewrite(query, **kwargs):
        counts["rewrite"] += 1
        return QueryRewriteResult(original_query=query, sub_questions=[SubQuestion(question="轴承", intent="检索")])

    def retrieve(queries, **kwargs):
        counts["retrieve"] += 1
        return MultiRetrievalResult(
            queries=queries,
            reranked=True,
            documents=[
                Document(
                    page_content="停机隔离后检查润滑。",
                    metadata={
                        "doc_id": "manual",
                        "chunk_id": "bearing",
                        "source": "manual.md",
                        "retrieval_score": 0.7,
                        "rerank_score": 0.9,
                    },
                )
            ],
        )

    def review(*args):
        counts["review"] += 1
        if counts["review"] == 1:
            interrupt("approve-manual")
        return ReviewDecision(llm_consulted=True, sufficient=False, next_queries=["润滑"], rule_hits=["grey_zone"])

    monkeypatch.setattr(manual_agent, "rewrite_query", rewrite)
    monkeypatch.setattr(manual_agent, "retrieve_multi", retrieve)
    monkeypatch.setattr(manual_agent, "assess_retrieval", lambda result: ["grey_zone"])
    monkeypatch.setattr(manual_agent, "review_retrieval", review)
    state = input_state("rag-resume")
    state.workflow.evidence_summary = "轴承温振异常"
    path = str(tmp_path / "rag-checkpoints.db")
    graph, saver, connection = compile_parent(nodes.manual_node, path, "manual")
    config = {"configurable": {"thread_id": state.context.trace_id}}
    assert graph.invoke(state, config, durability="sync")["__interrupt__"]
    connection.close()

    graph, saver, connection = compile_parent(nodes.manual_node, path, "manual")
    final = DiagnosisState.model_validate(graph.invoke(Command(resume=True), config, durability="sync"))
    assert counts == {"rewrite": 1, "retrieve": 2, "review": 2, "synthesize": 0}
    assert final.manual.generation_status == "SKIPPED" and final.manual.retrieval_rounds == 2
    assert final.manual.retrieval_artifact_id
    assert final.manual.evidences[0].locator == "manual.md"
    with get_db_session() as session:
        records = session.scalars(select(ExecutionRecord).where(ExecutionRecord.trace_id == state.context.trace_id)).all()
        assert len({r.invocation_id for r in records}) == 1
    connection.close()


def test_model_records_usage_without_raw_messages():
    class Chain:
        def invoke(self, inputs):
            return {
                "raw": SimpleNamespace(usage_metadata={"input_tokens": 3, "output_tokens": 2}),
                "parsed": {"result": "ok"},
                "parsing_error": None,
            }

    assert invoke_recorded(Chain(), {"private_text": "do-not-log"}, label="test", model_name="model", prompt_version="hash")
    with get_db_session() as session:
        event = session.scalars(select(ExecutionRecord).where(ExecutionRecord.agent == "model")).one()
        assert json.loads(event.metadata_json)["usage"]["input_tokens"] == 3
        assert "do-not-log" not in event.metadata_json


def test_artifact_is_trace_scoped_and_checksum_checked():
    from src.utils.execution_store import save_artifact

    ref = save_artifact("trace", "inv", "data", "fetch", "telemetry", [{"value": 42}])
    with pytest.raises(ValueError, match="不属于"):
        load_artifact(ref, trace_id="other")
    with get_db_session() as session:
        session.get(Artifact, ref).payload = "[]"
    with pytest.raises(ValueError, match="校验"):
        load_artifact(ref)


def test_same_data_subgraph_parallel_calls_are_isolated(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from typing_extensions import TypedDict

    from src.sub_agents.data_agent import data_nodes
    from src.sub_agents.data_agent.data_graph import data_agent_graph
    from src.utils import database

    engine = create_engine(
        f"sqlite:///{(tmp_path / 'audit.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "session_creater", sessionmaker(bind=engine))
    monkeypatch.setattr(data_nodes, "query_scada_telemetry", lambda *args, **kwargs: [])

    class Parent(TypedDict):
        outputs: list

    def call_children(state):
        requests = [
            DataRequest(
                trace_id="parallel",
                invocation_id="initial",
                device_id=device,
                start_time="2026-11-17T00:00:00",
                end_time="2026-11-17T00:30:00",
            )
            for device in ("PUMP-A", "PUMP-B")
        ]
        return {"outputs": data_agent_graph.batch([{"request": req} for req in requests])}

    builder = StateGraph(Parent)
    builder.add_node("data", call_children)
    builder.add_edge(START, "data")
    builder.add_edge("data", END)
    conn = sqlite3.connect(tmp_path / "parallel.db", check_same_thread=False)
    saver = SqliteSaver(conn, serde=get_checkpoint_serde())
    graph = builder.compile(checkpointer=saver)
    out = graph.invoke({"outputs": []}, {"configurable": {"thread_id": "parallel"}}, durability="sync")
    assert {item["data"].telemetry_ref.device_id for item in out["outputs"]} == {"PUMP-A", "PUMP-B"}
    with get_db_session() as session:
        events = session.scalars(select(ExecutionRecord).where(ExecutionRecord.stage == "fetch")).all()
        assert len({event.invocation_id for event in events}) == 2
    conn.close()
    engine.dispose()


def test_runner_archives_only_after_resume(tmp_path, monkeypatch):
    from src.orchestrator import runner
    from src.schemas.state import AlertSeverity, AlertState
    from src.utils.execution_store import _setup

    def pause(state):
        interrupt("approve")
        return {
            "alert": AlertState(
                severity=AlertSeverity.DANGER,
                popup_required=True,
                alert_id="test-alert-id",
                title="高危提醒",
                hard_triggers=["触发红线"],
            )
        }

    graph, saver, conn = compile_parent(pause, str(tmp_path / "pause.db"), "pause")
    monkeypatch.setattr(runner, "diagnosis_graph", graph)
    _setup()
    assert runner.run_diagnosis(input_state("pause-trace"))["__interrupt__"]
    with get_db_session() as session:
        assert not session.scalars(select(Artifact).where(Artifact.kind == "final_state")).all()
    final = runner.resume_diagnosis("pause-trace", resume_value=True)
    assert DiagnosisState.model_validate(final).alert.severity == AlertSeverity.DANGER
    with get_db_session() as session:
        assert len(session.scalars(select(Artifact).where(Artifact.kind == "final_state")).all()) == 1
    with pytest.raises(ValueError, match="可恢复"):
        runner.resume_diagnosis("pause-trace")
    conn.close()


def test_private_request_is_immutable_and_normalizes_time():
    req = DataRequest(
        trace_id="trace",
        invocation_id="call",
        device_id="pump",
        start_time="2026-11-17T08:00:00+08:00",
        end_time="2026-11-17T08:30:00+08:00",
    )
    assert req.start_time == "2026-11-17T00:00:00"
    with pytest.raises(ValidationError):
        req.device_id = "other"
    with pytest.raises(ValidationError):
        DataRequest(
            trace_id="t",
            invocation_id="i",
            device_id="p",
            start_time="2026-11-17T01:00:00",
            end_time="2026-11-17T00:00:00",
        )


def test_vision_receives_minimal_input_and_archives_observations(monkeypatch):
    from src.schemas.state import ImageRef
    from src.sub_agents.vision_agent import vision_nodes
    from src.sub_agents.vision_agent.vision_models import Observation, VisionImage

    seen = []

    def analyze(uri, private):
        assert set(type(private).model_fields) == {"request", "vision"}
        assert not hasattr(private, "data")
        seen.append(private.request.device_id)
        private.request.image_refs[0].source = "private-change"
        return VisionImage(
            natural_description="演示设备外观",
            observations=[Observation(target="机壳", finding="可见表面", polarity="normal", confidence=0.8)],
        )

    monkeypatch.setattr(vision_nodes, "analyze_one", analyze)
    state = input_state("vision-private")
    state.context.image_refs = [ImageRef(image_id="img", uri="demo.png")]
    result = nodes.vision_node(state)["vision"]
    assert result.status == "NO_DEFECT" and seen == [state.context.device_id]
    assert state.context.image_refs[0].source == ""
    assert len(result.artifact_ids) == 1
    archived = load_artifact(result.artifact_ids[0], trace_id=state.context.trace_id)
    assert archived["observations"][0]["polarity"] == "normal"


def test_runner_resumes_unfinished_failure_without_approval(tmp_path, monkeypatch):
    from src.orchestrator import runner

    calls = []

    def fail_once(state):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary failure")
        return {}

    graph, saver, conn = compile_parent(fail_once, str(tmp_path / "failed.db"), "failed")
    monkeypatch.setattr(runner, "diagnosis_graph", graph)
    with pytest.raises(RuntimeError, match="temporary failure"):
        runner.run_diagnosis(input_state("failure-resume"))
    assert runner.resume_diagnosis("failure-resume")
    assert len(calls) == 2
    conn.close()
