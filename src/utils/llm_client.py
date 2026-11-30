# src/utils/llm_client.py
"""大模型客户端（主助理推理 + 独立多模态视觉 + 独立规则复审）。
支持 DeepSeek 与 OpenAI 兼容多厂商（OpenAI / 通义千问 / 智谱 / Moonshot / 火山方舟 / 硅基流动 / Gemini / OpenRouter / 自定义），
从本地控制台配置 ``data/.llm_providers.json`` 与 ``.env`` 加载凭据并支持运行时热重载。源码不包含密钥值。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from threading import RLock
from typing import Any

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI

from src.utils.config_loader import ENV_PATH
from src.utils.llm_config import get_effective_provider_config
from src.utils.llm_errors import FatalSystemError

load_dotenv(ENV_PATH)

DEFAULT_MAX_TOKENS = int(os.getenv("DEEPSEEK_MAX_TOKENS", "32768"))
REVIEW_MAX_TOKENS = int(os.getenv("DEEPSEEK_REVIEW_MAX_TOKENS", "16384"))
_CLIENT_LOCK = RLock()
_ACTIVE_CONFIG: dict[str, Any] = {}


def _timeout_sec() -> float:
    return float(os.getenv("DEEPSEEK_TIMEOUT", os.getenv("LLM_TIMEOUT", "120")))


def _build_chat_client(
    cfg: dict[str, Any],
    *,
    model_name: str,
    max_tokens: int,
    max_retries: int,
):
    resolved_model = (model_name or cfg.get("model") or "deepseek-flash").strip()
    base_url = (cfg.get("base_url") or "").strip()
    api_key = (cfg.get("api_key") or "").strip() or "unconfigured-placeholder"
    timeout = _timeout_sec()

    if cfg.get("mode") == "deepseek":
        return init_chat_model(
            model=resolved_model,
            model_provider="deepseek",
            api_key=api_key,
            api_base=base_url or "https://api.deepseek.com",
            timeout=timeout,
            max_retries=max_retries,
            max_tokens=max_tokens,
            temperature=0,
            extra_body={"thinking": {"type": "disabled"}},
        )

    return ChatOpenAI(
        model=resolved_model,
        api_key=api_key,
        base_url=base_url or None,
        timeout=timeout,
        max_retries=max_retries,
        max_tokens=max_tokens,
        temperature=0,
    )


def _ensure_api_key_ready() -> None:
    if not str(_ACTIVE_CONFIG.get("api_key") or "").strip():
        label = _ACTIVE_CONFIG.get("label") or _ACTIVE_CONFIG.get("id") or "大模型"
        raise FatalSystemError(
            "API_CONFIG_MISSING",
            f"当前厂商（{label}）未配置 API Key，请在 PC 控制台「设置 → 智能助理 → 模型接口」填写密钥",
        )


def reload_llm_clients(*, config_path: Path | str | None = None) -> dict[str, Any]:
    """按最新厂商配置热重载主模型、视觉模型、复审模型及手册子图模型缓存。"""
    global model, vision_model, review_model, _ACTIVE_CONFIG
    cfg = get_effective_provider_config(config_path=config_path)
    primary_model = cfg["model"] or "deepseek-flash"
    vis_model_name = cfg["vision_model"] or primary_model
    review_model_name = (
        os.getenv("DEEPSEEK_REVIEW_MODEL", "").strip()
        if cfg["id"] == "deepseek"
        else ""
    ) or primary_model

    with _CLIENT_LOCK:
        _ACTIVE_CONFIG = dict(cfg)
        model = _build_chat_client(
            cfg,
            model_name=primary_model,
            max_tokens=DEFAULT_MAX_TOKENS,
            max_retries=1,
        )
        vision_model = _build_chat_client(
            cfg,
            model_name=vis_model_name,
            max_tokens=DEFAULT_MAX_TOKENS,
            max_retries=0,
        )
        review_model = _build_chat_client(
            cfg,
            model_name=review_model_name,
            max_tokens=REVIEW_MAX_TOKENS,
            max_retries=1,
        )

    try:
        from src.sub_agents.manual_agent import manual_llm

        manual_llm.reset_llm_cache(config_path=config_path)
    except Exception:
        pass

    return dict(cfg)


def get_model():
    with _CLIENT_LOCK:
        return model


def get_vision_model():
    with _CLIENT_LOCK:
        return vision_model


def get_review_model():
    with _CLIENT_LOCK:
        return review_model


def get_active_client_config() -> dict[str, Any]:
    with _CLIENT_LOCK:
        return dict(_ACTIVE_CONFIG)


#: 主诊断与对话模型单例（支持 reload_llm_clients 热替换）。
model: Any = None
#: Step 3 多模态视觉模型单例。
vision_model: Any = None
#: 独立安全与规程复审模型单例。
review_model: Any = None

reload_llm_clients()


def _invoke_model_structured(target_model, schema, prompt_name: str, payload: dict, *, label: str):
    """共享 Prompt 加载、结构化输出绑定与调用指标记录。"""
    import yaml
    from src.utils.execution_store import invoke_recorded

    _ensure_api_key_ready()
    path = Path(__file__).resolve().parents[2] / "configs/prompts" / f"{prompt_name}.yaml"
    prompt = yaml.safe_load(path.read_text(encoding="utf-8"))
    chain = (
        ChatPromptTemplate.from_messages([("system", prompt["system"]), ("human", "{payload}")])
        | target_model.with_structured_output(schema, include_raw=True)
    )
    result = invoke_recorded(
        chain,
        {"payload": json.dumps(payload, ensure_ascii=False, default=str)},
        label=label,
        model_name=getattr(target_model, "model_name", _ACTIVE_CONFIG.get("model", "")),
        prompt_version=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    if result is None:
        raise ValueError("模型未返回有效结构化结果")
    return result if isinstance(result, schema) else schema.model_validate(result)


def invoke_structured(schema, prompt_name: str, payload: dict):
    """主模型结构化调用。"""
    return _invoke_model_structured(get_model(), schema, prompt_name, payload, label=prompt_name)


def invoke_review_structured(schema, prompt_name: str, payload: dict):
    """独立复审模型结构化调用。"""
    return _invoke_model_structured(
        get_review_model(), schema, prompt_name, payload, label=f"review:{prompt_name}"
    )


def invoke_tool_loop(
    tools: list,
    prompt_name: str,
    payload: dict,
    *,
    finalize_tool_name: str = "FinalizeDiagnosisTurnTool",
    max_rounds: int = 6,
) -> list[dict]:
    """主模型工具调用循环：收集多条结构化工具调用并记录指标。"""
    import yaml
    from langchain_core.messages import HumanMessage, SystemMessage
    from src.utils.execution_store import invoke_tool_loop_recorded

    _ensure_api_key_ready()
    active_model = get_model()
    path = Path(__file__).resolve().parents[2] / "configs/prompts" / f"{prompt_name}.yaml"
    prompt = yaml.safe_load(path.read_text(encoding="utf-8"))
    messages = [
        SystemMessage(content=prompt["system"]),
        HumanMessage(content=json.dumps(payload, ensure_ascii=False, default=str)),
    ]
    return invoke_tool_loop_recorded(
        active_model,
        tools,
        messages,
        label=prompt_name,
        model_name=getattr(active_model, "model_name", _ACTIVE_CONFIG.get("model", "")),
        prompt_version=hashlib.sha256(path.read_bytes()).hexdigest(),
        finalize_tool_name=finalize_tool_name,
        max_rounds=max_rounds,
    )
