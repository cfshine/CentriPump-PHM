"""上游大模型与系统接口致命故障分类与快速熔断。"""

from __future__ import annotations

import httpx
import openai


class FatalSystemError(RuntimeError):
    """不可通过局部降级掩盖的全局系统或上游 API 故障（如 401/402/网络不可达）。"""

    def __init__(self, error_code: str, user_message: str, raw_detail: str = "") -> None:
        super().__init__(user_message)
        self.error_code = error_code
        self.user_message = user_message
        self.raw_detail = raw_detail or user_message


def _iter_exception_chain(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def classify_fatal_error(exc: BaseException) -> FatalSystemError | None:
    """将上游 API / 网络 / 密钥配置故障映射为前端可感知的致命错误；普通业务校验异常返回 None。"""
    for err in _iter_exception_chain(exc):
        if isinstance(err, FatalSystemError):
            return err

    for err in _iter_exception_chain(exc):
        status_code = getattr(err, "status_code", None)
        if status_code is None and getattr(err, "response", None) is not None:
            status_code = getattr(err.response, "status_code", None)

        msg = str(err)
        low = msg.lower()
        raw = f"{type(err).__name__}: {msg}"

        if status_code == 402 or "insufficient balance" in low or "insufficient_balance_error" in low:
            return FatalSystemError(
                "API_INSUFFICIENT_BALANCE",
                "模型服务余额不足（402），请联系管理员充值后重试",
                raw,
            )
        if status_code == 401 or "invalid api key" in low or "authentication" in low or "authentication_error" in low:
            return FatalSystemError(
                "API_AUTH_FAILED",
                "模型 API 密钥无效或已过期（401），请检查后端配置",
                raw,
            )
        if status_code == 403 or "permission denied" in low or "permission_error" in low:
            return FatalSystemError(
                "API_PERMISSION_DENIED",
                "模型 API 无访问权限（403），请检查后端配置",
                raw,
            )
        if status_code == 429 or "rate limit" in low or "rate_limit_error" in low:
            return FatalSystemError(
                "API_RATE_LIMITED",
                "模型服务触发限流（429），请稍后重试",
                raw,
            )
        if isinstance(status_code, int) and status_code >= 500:
            return FatalSystemError(
                "API_SERVER_ERROR",
                "上游模型服务暂时不可用，请稍后重试",
                raw,
            )
        if any(hint in low for hint in ("internal server error", "bad gateway", "service unavailable")):
            return FatalSystemError(
                "API_SERVER_ERROR",
                "上游模型服务暂时不可用，请稍后重试",
                raw,
            )
        if isinstance(err, (openai.APITimeoutError, httpx.TimeoutException)):
            return FatalSystemError(
                "API_TIMEOUT",
                "模型服务响应超时，请稍后重试",
                raw,
            )
        if isinstance(err, (openai.APIConnectionError, httpx.ConnectError, httpx.HTTPError)):
            return FatalSystemError(
                "API_CONNECTION_ERROR",
                "无法连接上游模型服务，请检查网络配置",
                raw,
            )
        if "未配置大模型" in msg or ("DEEPSEEK_API_KEY" in msg and "设置" in msg):
            return FatalSystemError(
                "API_CONFIG_MISSING",
                "后端未配置大模型 API 密钥，请联系管理员",
                raw,
            )
        if isinstance(err, openai.APIError):
            return FatalSystemError(
                "API_REQUEST_ERROR",
                "上游模型接口调用异常，请稍后重试",
                raw,
            )

    return None


def raise_if_fatal(exc: BaseException) -> None:
    """若异常属于全局致命故障，立即转换为 FatalSystemError 向上抛出。"""
    fatal = classify_fatal_error(exc)
    if fatal is not None:
        raise fatal from exc
