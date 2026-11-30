"""独立于 checkpoint 的业务证据与执行记录；不保存凭据或模型隐藏思维。"""
import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4
from contextvars import ContextVar
from threading import RLock
from weakref import WeakSet

from sqlalchemy import Column, Float, Integer, String, Text, select
from langgraph.errors import GraphBubbleUp
from src.utils.database import Base, get_db_session
from src.utils.llm_errors import raise_if_fatal

_stage_identity = ContextVar("phm_stage_identity", default=None)
_schema_lock = RLock()
_initialized = WeakSet()


class Artifact(Base):
    __tablename__ = "diagnosis_artifacts"
    id = Column(String(64), primary_key=True)
    trace_id = Column(String(128), index=True, nullable=False)
    invocation_id = Column(String(128), index=True, nullable=False)
    agent = Column(String(64), nullable=False)
    stage = Column(String(64), nullable=False)
    kind = Column(String(64), nullable=False)
    payload = Column(Text, nullable=False)
    sha256 = Column(String(64), nullable=False)
    created_at = Column(String(40), nullable=False)


class ExecutionRecord(Base):
    __tablename__ = "diagnosis_executions"
    id = Column(String(64), primary_key=True)
    trace_id = Column(String(128), index=True, nullable=False)
    invocation_id = Column(String(128), index=True, nullable=False)
    agent = Column(String(64), nullable=False)
    stage = Column(String(64), nullable=False)
    attempt = Column(Integer, nullable=False)
    status = Column(String(24), nullable=False)
    started_at = Column(String(40), nullable=False)
    elapsed_ms = Column(Float, nullable=False, default=0)
    metadata_json = Column(Text, nullable=False, default="{}")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _setup():
    # 使用 database 模块的当前 engine，便于隔离测试和后续配置。
    from src.utils import database
    with _schema_lock:
        if database.engine not in _initialized:
            Base.metadata.create_all(database.engine, tables=[Artifact.__table__, ExecutionRecord.__table__])
            _initialized.add(database.engine)


def invocation_id(trace_id: str, agent: str) -> str:
    """父任务 namespace 保持恢复身份稳定；独立调用创建新的调用身份。"""
    try:
        from langgraph.config import get_config
        cfg = get_config()
        namespace = cfg.get("metadata", {}).get("langgraph_checkpoint_ns")
        namespace = namespace or cfg.get("configurable", {}).get("checkpoint_ns")
    except RuntimeError:
        namespace = None
    return hashlib.sha256(f"{trace_id}:{agent}:{namespace or uuid4().hex}".encode()).hexdigest()


def save_artifact(trace_id, invocation, agent, stage, kind, payload) -> str:
    _setup()
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(body.encode()).hexdigest()
    identity = hashlib.sha256(f"{trace_id}:{invocation}:{agent}:{stage}:{kind}:{digest}".encode()).hexdigest()
    with get_db_session() as session:
        if session.get(Artifact, identity) is None:
            session.add(Artifact(id=identity, trace_id=trace_id, invocation_id=invocation,
                agent=agent, stage=stage, kind=kind, payload=body, sha256=digest, created_at=_now()))
    return identity


def load_artifact(identity: str, *, trace_id: str | None = None):
    _setup()
    with get_db_session() as session:
        row = session.get(Artifact, identity)
        if row is None or (trace_id is not None and row.trace_id != trace_id):
            raise ValueError("证据引用不存在或不属于当前诊断")
        if hashlib.sha256(row.payload.encode()).hexdigest() != row.sha256:
            raise ValueError("证据内容校验失败")
        return json.loads(row.payload)


@contextmanager
def stage_record(trace_id, invocation, agent, stage):
    """阶段记录每次尝试；恢复后不会覆盖原有失败/中断尝试。"""
    _setup()
    identity = uuid4().hex
    with get_db_session() as session:
        attempt = len(session.scalars(select(ExecutionRecord.id).where(
            ExecutionRecord.invocation_id == invocation, ExecutionRecord.agent == agent,
            ExecutionRecord.stage == stage)).all()) + 1
        session.add(ExecutionRecord(id=identity, trace_id=trace_id, invocation_id=invocation,
            agent=agent, stage=stage, attempt=attempt, status="RUNNING", started_at=_now()))
    info = {"status": "SUCCEEDED"}
    started = perf_counter()
    token = _stage_identity.set((trace_id, invocation, agent, stage))
    try:
        yield info
    except GraphBubbleUp:
        info.update(status="INTERRUPTED")
        raise
    except Exception as exc:
        info.update(status="FAILED", error_type=type(exc).__name__)
        raise
    except BaseException:
        info.update(status="ABORTED")
        raise
    finally:
        _stage_identity.reset(token)
        elapsed = (perf_counter() - started) * 1000
        with get_db_session() as session:
            row = session.get(ExecutionRecord, identity)
            row.status = info.pop("status")
            row.elapsed_ms = elapsed
            row.metadata_json = json.dumps(info, ensure_ascii=False, default=str)


def _accumulate_usage(acc: dict[str, int], raw_msg) -> None:
    response_metadata = getattr(raw_msg, "response_metadata", None) or {}
    usage = getattr(raw_msg, "usage_metadata", None) or response_metadata.get("token_usage") or {}
    if not isinstance(usage, dict):
        return
    in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    acc["input_tokens"] = acc.get("input_tokens", 0) + in_tok
    acc["output_tokens"] = acc.get("output_tokens", 0) + out_tok
    acc["total_tokens"] = acc.get("total_tokens", 0) + tot_tok


def invoke_recorded(chain, inputs, *, label: str, model_name: str, prompt_version: str):
    """只归档公开调用指标；不保存原始消息、密钥或隐藏推理内容。"""
    current = _stage_identity.get()
    if current:
        trace, invocation, _, _ = current
    else:
        from src.core.logger import get_log_context
        trace = get_log_context().trace_id
        trace = trace if trace != "-" else "standalone-" + uuid4().hex
        invocation = invocation_id(trace, "model")
    with stage_record(trace, invocation, "model", label) as event:
        event.update(model=model_name, prompt_version=prompt_version)
        try:
            response = chain.invoke(inputs)
        except Exception as exc:
            raise_if_fatal(exc)
            raise
        if not isinstance(response, dict) or "raw" not in response:
            raise ValueError("模型调用必须启用 include_raw 以记录用量")
        raw = response["raw"]
        response_metadata = getattr(raw, "response_metadata", None) or {}
        event["usage"] = getattr(raw, "usage_metadata", None) or response_metadata.get("token_usage", {})
        event["response"] = {key: response_metadata[key] for key in
            ("model_name", "model", "system_fingerprint", "finish_reason") if key in response_metadata}
        if response.get("parsing_error") is not None or response.get("parsed") is None:
            raise ValueError("模型结构化输出解析失败")
        return response["parsed"]


def invoke_tool_loop_recorded(
    target_model,
    tools: list,
    messages: list,
    *,
    label: str,
    model_name: str,
    prompt_version: str,
    finalize_tool_name: str = "FinalizeDiagnosisTurnTool",
    batch_tool_names: tuple[str, ...] = ("SubmitAnalysisListTool",),
    max_rounds: int = 6,
) -> list[dict]:
    """执行工具调用循环（支持单轮批量注入与多轮增量提交）并仅归档公开用量，绝不保存原始文本。"""
    from langchain_core.messages import ToolMessage

    current = _stage_identity.get()
    if current:
        trace, invocation, _, _ = current
    else:
        from src.core.logger import get_log_context
        trace = get_log_context().trace_id
        trace = trace if trace != "-" else "standalone-" + uuid4().hex
        invocation = invocation_id(trace, "model")

    with stage_record(trace, invocation, "model", label) as event:
        event.update(model=model_name, prompt_version=prompt_version)
        usage_acc: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        collected: list[dict] = []
        non_finalize_count = 0
        history = list(messages)
        last_meta: dict = {}

        for round_idx in range(max_rounds):
            tool_choice = "required" if non_finalize_count == 0 else "auto"
            bound = target_model.bind_tools(tools, tool_choice=tool_choice)
            try:
                ai_msg = bound.invoke(history)
            except Exception as exc:
                raise_if_fatal(exc)
                raise
            _accumulate_usage(usage_acc, ai_msg)
            last_meta = getattr(ai_msg, "response_metadata", None) or {}
            history.append(ai_msg)

            tool_calls = list(getattr(ai_msg, "tool_calls", None) or [])
            invalid_calls = list(getattr(ai_msg, "invalid_tool_calls", None) or [])
            raw_calls = list((getattr(ai_msg, "additional_kwargs", None) or {}).get("tool_calls") or [])
            event["rounds"] = round_idx + 1
            if not tool_calls and not invalid_calls and not raw_calls:
                if non_finalize_count > 0:
                    break
                continue

            hit_finalize = False
            responded_ids: set[str] = set()
            for tc_idx, tc in enumerate(tool_calls):
                tc_name = str(tc.get("name", ""))
                tc_args = dict(tc.get("args") or {})
                tc_id = str(tc.get("id") or f"call_{round_idx}_{tc_idx}")
                responded_ids.add(tc_id)
                collected.append({"name": tc_name, "args": tc_args})
                if tc_name in batch_tool_names:
                    batch_nodes = tc_args.get("nodes")
                    if isinstance(batch_nodes, list) and len(batch_nodes) > 0:
                        non_finalize_count += len(batch_nodes)
                        hit_finalize = True
                        history.append(ToolMessage(tool_call_id=tc_id, content="recorded"))
                    else:
                        history.append(
                            ToolMessage(
                                tool_call_id=tc_id,
                                content="请至少在 nodes 列表中传入一条诊断逻辑节点再提交。",
                            )
                        )
                elif tc_name == finalize_tool_name:
                    if non_finalize_count == 0:
                        history.append(
                            ToolMessage(
                                tool_call_id=tc_id,
                                content="请先调用 EmitLogicNodeTool 输出诊断逻辑节点，再结束回合。",
                            )
                        )
                        continue
                    hit_finalize = True
                    history.append(ToolMessage(tool_call_id=tc_id, content="recorded"))
                else:
                    non_finalize_count += 1
                    history.append(ToolMessage(tool_call_id=tc_id, content="recorded"))

            for inv in invalid_calls:
                inv_id = str(inv.get("id") or "")
                if inv_id and inv_id not in responded_ids:
                    responded_ids.add(inv_id)
                    history.append(
                        ToolMessage(
                            tool_call_id=inv_id,
                            content="该条工具参数解析失败；若核心逻辑节点已录入，请直接调用 FinalizeDiagnosisTurnTool 结束本轮，或补发该节点。",
                        )
                    )

            for rc in raw_calls:
                raw_id = str(rc.get("id") or "")
                if raw_id and raw_id not in responded_ids:
                    responded_ids.add(raw_id)
                    history.append(ToolMessage(tool_call_id=raw_id, content="invalid tool call skipped"))

            if hit_finalize and non_finalize_count > 0:
                break

        event["usage"] = usage_acc
        event["tool_calls"] = len(collected)
        event["response"] = {
            key: last_meta[key]
            for key in ("model_name", "model", "system_fingerprint", "finish_reason")
            if key in last_meta
        }
        if non_finalize_count == 0:
            raise ValueError("模型未调用诊断逻辑链绑定工具")
        return collected


def execution_history(trace_id: str) -> list[dict]:
    _setup()
    with get_db_session() as session:
        rows = session.scalars(select(ExecutionRecord).where(ExecutionRecord.trace_id == trace_id)
            .order_by(ExecutionRecord.started_at, ExecutionRecord.id)).all()
        return [dict(agent=row.agent, stage=row.stage, invocation_id=row.invocation_id,
                     attempt=row.attempt, status=row.status, started_at=row.started_at,
                     elapsed_ms=row.elapsed_ms, metadata=json.loads(row.metadata_json)) for row in rows]


def artifact_index(trace_id: str) -> list[dict]:
    _setup()
    with get_db_session() as session:
        rows = session.scalars(select(Artifact).where(Artifact.trace_id == trace_id)
                               .order_by(Artifact.created_at)).all()
        return [dict(id=row.id, kind=row.kind, agent=row.agent, stage=row.stage,
                     sha256=row.sha256, created_at=row.created_at) for row in rows]
