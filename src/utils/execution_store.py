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
        response = chain.invoke(inputs)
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
