"""多厂商大模型接口配置仓库（支持按厂商独立保存 Base URL / API Key / 模型名并热切换）。

持久化路径默认 ``data/.llm_providers.json``（已加入 .gitignore，不提交至版本库），
未在控制台保存时自动回退读取 ``.env`` 对应环境变量与厂商默认预设。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from threading import RLock
import time
from typing import Any
import urllib.error
import urllib.request

from dotenv import load_dotenv

from src.utils.config_loader import ENV_PATH, PROJECT_PATH

load_dotenv(ENV_PATH)

DEFAULT_LLM_CONFIG_PATH = PROJECT_PATH / "data" / ".llm_providers.json"
_CONFIG_LOCK = RLock()


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    label: str
    mode: str  # "deepseek" | "openai_compat"
    default_base_url: str
    default_model: str
    default_vision_model: str
    model_suggestions: tuple[str, ...]
    vision_suggestions: tuple[str, ...]
    env_key: str
    env_base_url: str
    env_model: str = ""
    env_vision_model: str = ""


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        mode="deepseek",
        default_base_url="https://api.deepseek.com",
        default_model="deepseek-flash",
        default_vision_model="deepseek-flash",
        model_suggestions=("deepseek-chat", "deepseek-flash", "deepseek-reasoner"),
        vision_suggestions=("deepseek-flash", "deepseek-chat"),
        env_key="DEEPSEEK_API_KEY",
        env_base_url="DEEPSEEK_BASE_URL",
        env_model="DEEPSEEK_MODEL",
        env_vision_model="DEEPSEEK_VISION_MODEL",
    ),
    ProviderPreset(
        id="openai",
        label="OpenAI",
        mode="openai_compat",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        default_vision_model="gpt-4o-mini",
        model_suggestions=("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"),
        vision_suggestions=("gpt-4o-mini", "gpt-4o", "gpt-4.1"),
        env_key="OPENAI_API_KEY",
        env_base_url="OPENAI_BASE_URL",
        env_model="OPENAI_MODEL",
        env_vision_model="OPENAI_VISION_MODEL",
    ),
    ProviderPreset(
        id="qwen",
        label="通义千问",
        mode="openai_compat",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        default_vision_model="qwen-vl-max",
        model_suggestions=("qwen-plus", "qwen-max", "qwen-turbo", "qwen3-32b"),
        vision_suggestions=("qwen-vl-max", "qwen-vl-plus"),
        env_key="DASHSCOPE_API_KEY",
        env_base_url="DASHSCOPE_BASE_URL",
        env_model="DASHSCOPE_MODEL",
        env_vision_model="DASHSCOPE_VISION_MODEL",
    ),
    ProviderPreset(
        id="zhipu",
        label="智谱 GLM",
        mode="openai_compat",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4-flash",
        default_vision_model="glm-4v-flash",
        model_suggestions=("glm-4-flash", "glm-4-plus", "glm-4-air"),
        vision_suggestions=("glm-4v-flash", "glm-4v-plus"),
        env_key="ZHIPUAI_API_KEY",
        env_base_url="ZHIPUAI_BASE_URL",
        env_model="ZHIPUAI_MODEL",
        env_vision_model="ZHIPUAI_VISION_MODEL",
    ),
    ProviderPreset(
        id="moonshot",
        label="Moonshot",
        mode="openai_compat",
        default_base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-8k",
        default_vision_model="moonshot-v1-8k-vision-preview",
        model_suggestions=("moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"),
        vision_suggestions=("moonshot-v1-8k-vision-preview", "moonshot-v1-32k-vision-preview"),
        env_key="MOONSHOT_API_KEY",
        env_base_url="MOONSHOT_BASE_URL",
        env_model="MOONSHOT_MODEL",
        env_vision_model="MOONSHOT_VISION_MODEL",
    ),
    ProviderPreset(
        id="volcengine",
        label="火山方舟",
        mode="openai_compat",
        default_base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-1-5-pro-32k-250115",
        default_vision_model="doubao-1-5-vision-pro-32k-250115",
        model_suggestions=("doubao-1-5-pro-32k-250115", "doubao-1-5-lite-32k-250115"),
        vision_suggestions=("doubao-1-5-vision-pro-32k-250115",),
        env_key="ARK_API_KEY",
        env_base_url="ARK_BASE_URL",
        env_model="ARK_MODEL",
        env_vision_model="ARK_VISION_MODEL",
    ),
    ProviderPreset(
        id="siliconflow",
        label="硅基流动",
        mode="openai_compat",
        default_base_url="https://api.siliconflow.cn/v1",
        default_model="Qwen/Qwen2.5-72B-Instruct",
        default_vision_model="Qwen/Qwen2.5-VL-72B-Instruct",
        model_suggestions=("Qwen/Qwen2.5-72B-Instruct", "deepseek-ai/DeepSeek-V3", "THUDM/glm-4-9b-chat"),
        vision_suggestions=("Qwen/Qwen2.5-VL-72B-Instruct", "Pro/Qwen/Qwen2.5-VL-7B-Instruct"),
        env_key="SILICONFLOW_API_KEY",
        env_base_url="SILICONFLOW_BASE_URL",
        env_model="SILICONFLOW_MODEL",
        env_vision_model="SILICONFLOW_VISION_MODEL",
    ),
    ProviderPreset(
        id="gemini",
        label="Gemini",
        mode="openai_compat",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        default_model="gemini-2.5-flash",
        default_vision_model="gemini-2.5-flash",
        model_suggestions=("gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"),
        vision_suggestions=("gemini-2.5-flash", "gemini-2.5-pro"),
        env_key="GEMINI_API_KEY",
        env_base_url="GEMINI_BASE_URL",
        env_model="GEMINI_MODEL",
        env_vision_model="GEMINI_VISION_MODEL",
    ),
    ProviderPreset(
        id="openrouter",
        label="OpenRouter",
        mode="openai_compat",
        default_base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4o-mini",
        default_vision_model="openai/gpt-4o-mini",
        model_suggestions=("openai/gpt-4o-mini", "deepseek/deepseek-chat", "google/gemini-2.5-flash"),
        vision_suggestions=("openai/gpt-4o-mini", "google/gemini-2.5-flash"),
        env_key="OPENROUTER_API_KEY",
        env_base_url="OPENROUTER_BASE_URL",
        env_model="OPENROUTER_MODEL",
        env_vision_model="OPENROUTER_VISION_MODEL",
    ),
    ProviderPreset(
        id="custom",
        label="自定义兼容",
        mode="openai_compat",
        default_base_url="",
        default_model="",
        default_vision_model="",
        model_suggestions=(),
        vision_suggestions=(),
        env_key="LLM_API_KEY",
        env_base_url="LLM_BASE_URL",
        env_model="LLM_MODEL",
        env_vision_model="LLM_VISION_MODEL",
    ),
)

PROVIDER_MAP: dict[str, ProviderPreset] = {p.id: p for p in PROVIDER_PRESETS}


def resolve_llm_config_path(config_path: Path | str | None = None) -> Path:
    if config_path is not None:
        return Path(config_path)
    env_override = os.getenv("PHM_LLM_CONFIG_PATH", "").strip()
    if env_override:
        return Path(env_override)
    return DEFAULT_LLM_CONFIG_PATH


def mask_api_key(key: str) -> str:
    cleaned = (key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:4]}••••{cleaned[-4:]}"


def _read_raw_store(config_path: Path | str | None = None) -> dict[str, Any]:
    path = resolve_llm_config_path(config_path)
    with _CONFIG_LOCK:
        if not path.is_file():
            return {"active_provider": "deepseek", "providers": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"active_provider": "deepseek", "providers": {}}
            active = str(data.get("active_provider") or "deepseek").strip()
            if active not in PROVIDER_MAP:
                active = "deepseek"
            providers = data.get("providers")
            if not isinstance(providers, dict):
                providers = {}
            return {"active_provider": active, "providers": providers}
        except Exception:
            return {"active_provider": "deepseek", "providers": {}}


def _write_raw_store(data: dict[str, Any], config_path: Path | str | None = None) -> None:
    path = resolve_llm_config_path(config_path)
    with _CONFIG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)


def _resolve_provider_entry(preset: ProviderPreset, saved_map: dict[str, Any]) -> dict[str, Any]:
    saved = saved_map.get(preset.id)
    if not isinstance(saved, dict):
        saved = {}

    saved_url = str(saved.get("base_url") or "").strip()
    env_url = os.getenv(preset.env_base_url, "").strip() if preset.env_base_url else ""
    base_url = saved_url or env_url or preset.default_base_url

    saved_key = str(saved.get("api_key") or "").strip()
    env_key = os.getenv(preset.env_key, "").strip() if preset.env_key else ""
    if saved_key:
        api_key = saved_key
        key_source = "saved"
    elif env_key:
        api_key = env_key
        key_source = "env"
    else:
        api_key = ""
        key_source = "none"

    saved_model = str(saved.get("model") or "").strip()
    env_model = os.getenv(preset.env_model, "").strip() if preset.env_model else ""
    model = saved_model or env_model or preset.default_model

    saved_vision = str(saved.get("vision_model") or "").strip()
    env_vision = os.getenv(preset.env_vision_model, "").strip() if preset.env_vision_model else ""
    vision_model = saved_vision or env_vision or preset.default_vision_model or model

    return {
        "id": preset.id,
        "label": preset.label,
        "mode": preset.mode,
        "base_url": base_url,
        "default_base_url": preset.default_base_url,
        "api_key": api_key,
        "has_api_key": bool(api_key),
        "has_saved_key": bool(saved_key),
        "api_key_masked": mask_api_key(api_key),
        "key_source": key_source,
        "model": model,
        "vision_model": vision_model,
        "default_model": preset.default_model,
        "default_vision_model": preset.default_vision_model,
        "model_suggestions": list(preset.model_suggestions),
        "vision_suggestions": list(preset.vision_suggestions),
    }


def get_effective_provider_config(
    provider_id: str | None = None,
    *,
    config_path: Path | str | None = None,
) -> dict[str, Any]:
    """返回指定厂商（或当前激活厂商）的完整生效配置（含明文 api_key，仅供后端内部调用）。"""
    store = _read_raw_store(config_path)
    target_id = (provider_id or store["active_provider"] or "deepseek").strip()
    if target_id not in PROVIDER_MAP:
        raise ValueError(f"不支持的模型厂商：{target_id}")
    entry = _resolve_provider_entry(PROVIDER_MAP[target_id], store["providers"])
    entry["is_active"] = target_id == store["active_provider"]
    return entry


def get_public_llm_settings(*, config_path: Path | str | None = None) -> dict[str, Any]:
    """返回控制台展示用的脱敏多厂商配置（不含任何明文密钥）。"""
    store = _read_raw_store(config_path)
    active_id = store["active_provider"]
    items: list[dict[str, Any]] = []
    active_item: dict[str, Any] | None = None

    for preset in PROVIDER_PRESETS:
        full = _resolve_provider_entry(preset, store["providers"])
        is_active = preset.id == active_id
        public = {
            "id": full["id"],
            "label": full["label"],
            "mode": full["mode"],
            "base_url": full["base_url"],
            "default_base_url": full["default_base_url"],
            "model": full["model"],
            "vision_model": full["vision_model"],
            "default_model": full["default_model"],
            "default_vision_model": full["default_vision_model"],
            "model_suggestions": full["model_suggestions"],
            "vision_suggestions": full["vision_suggestions"],
            "has_api_key": full["has_api_key"],
            "has_saved_key": full["has_saved_key"],
            "api_key_masked": full["api_key_masked"],
            "key_source": full["key_source"],
            "is_active": is_active,
        }
        items.append(public)
        if is_active:
            active_item = public

    if active_item is None and items:
        active_item = items[0]

    return {
        "active_provider": active_item["id"] if active_item else "deepseek",
        "active_label": active_item["label"] if active_item else "DeepSeek",
        "active_base_url": active_item["base_url"] if active_item else "",
        "active_model": active_item["model"] if active_item else "",
        "active_vision_model": active_item["vision_model"] if active_item else "",
        "active_configured": bool(active_item and active_item["has_api_key"] and active_item["base_url"]),
        "providers": items,
    }


def _validate_base_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头")
    return cleaned.rstrip("/")


def update_provider_config(
    provider_id: str,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
    model: str | None = None,
    vision_model: str | None = None,
    activate: bool = False,
    config_path: Path | str | None = None,
) -> dict[str, Any]:
    """保存指定厂商的 Base URL、密钥与模型配置，并可选择立即切换为当前生效厂商。"""
    pid = (provider_id or "").strip()
    if pid not in PROVIDER_MAP:
        raise ValueError(f"不支持的模型厂商：{pid}")

    with _CONFIG_LOCK:
        store = _read_raw_store(config_path)
        providers = dict(store.get("providers") or {})
        existing = dict(providers.get(pid) or {})

        if base_url is not None:
            cleaned_url = _validate_base_url(base_url)
            if cleaned_url:
                existing["base_url"] = cleaned_url
            else:
                existing.pop("base_url", None)

        if clear_api_key:
            existing.pop("api_key", None)
        elif api_key is not None and api_key.strip():
            existing["api_key"] = api_key.strip()

        if model is not None:
            cleaned_model = model.strip()
            if cleaned_model:
                existing["model"] = cleaned_model
            else:
                existing.pop("model", None)

        if vision_model is not None:
            cleaned_vis = vision_model.strip()
            if cleaned_vis:
                existing["vision_model"] = cleaned_vis
            else:
                existing.pop("vision_model", None)

        providers[pid] = existing
        store["providers"] = providers
        if activate:
            effective = _resolve_provider_entry(PROVIDER_MAP[pid], providers)
            if not effective["base_url"]:
                raise ValueError("启用前请先填写有效的 Base URL")
            if not effective["model"]:
                raise ValueError("启用前请先填写推理模型名称")
            store["active_provider"] = pid

        _write_raw_store(store, config_path)

    return get_public_llm_settings(config_path=config_path)


def test_provider_connection(
    provider_id: str,
    *,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    config_path: Path | str | None = None,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """使用最小 1-token 对话探测验证厂商 Base URL、密钥与模型是否连通。"""
    eff = get_effective_provider_config(provider_id, config_path=config_path)
    target_url = _validate_base_url(base_url) if base_url.strip() else eff["base_url"].rstrip("/")
    target_key = api_key.strip() or eff["api_key"]
    target_model = model.strip() or eff["model"]

    if not target_url:
        raise ValueError("请先填写 Base URL")
    if not target_key:
        raise ValueError("请先填写或保存 API Key")
    if not target_model:
        raise ValueError("请先填写推理模型名称")

    endpoint = target_url if target_url.endswith("/chat/completions") else f"{target_url}/chat/completions"
    body: dict[str, Any] = {
        "model": target_model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "temperature": 0,
    }
    if eff["mode"] == "deepseek":
        body["thinking"] = {"type": "disabled"}

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {target_key}",
        },
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200))
            _ = resp.read(2048)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "provider": eff["id"],
            "label": eff["label"],
            "model": target_model,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "detail": f"连通正常（{target_model} · {elapsed_ms} ms）",
        }
    except urllib.error.HTTPError as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        code = int(exc.code)
        raw_err = exc.read(512).decode("utf-8", errors="replace").strip()
        if code == 401:
            msg = "鉴权失败（401）：API Key 无效或已过期"
        elif code == 402:
            msg = "账户余额不足（402）：请充值后重试"
        elif code == 403:
            msg = "无访问权限（403）：请检查密钥或模型权限"
        elif code == 404:
            msg = f"接口或模型不存在（404）：请核对 Base URL 与模型名 {target_model}"
        elif code == 429:
            msg = "触发限流（429）：接口连通但当前请求受限"
        elif code >= 500:
            msg = f"上游服务异常（{code}）"
        else:
            msg = f"请求被拒绝（HTTP {code}）"
        if raw_err:
            msg = f"{msg} · {raw_err[:120]}"
        return {
            "ok": False,
            "provider": eff["id"],
            "label": eff["label"],
            "model": target_model,
            "status_code": code,
            "elapsed_ms": elapsed_ms,
            "detail": msg,
        }
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "provider": eff["id"],
            "label": eff["label"],
            "model": target_model,
            "status_code": 0,
            "elapsed_ms": elapsed_ms,
            "detail": f"连接失败：{type(exc).__name__}（{str(exc)[:120]}）",
        }


__all__ = [
    "DEFAULT_LLM_CONFIG_PATH",
    "PROVIDER_MAP",
    "PROVIDER_PRESETS",
    "ProviderPreset",
    "get_effective_provider_config",
    "get_public_llm_settings",
    "mask_api_key",
    "resolve_llm_config_path",
    "test_provider_connection",
    "update_provider_config",
]
