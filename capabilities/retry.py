"""模型调用的业务级重试：区分「值得重试」和「重试也没用」。

为什么需要它（2026-11-18 真实使用触发）：
- 当天实测撞上 429 限流，会话直接中断；框架自带的 `max_retries` 只在
  SDK 判定为瞬时错误时才重试，限流常常被当成普通失败直接抛出。
- 更重要的是**不该重试的错误**：认证失败、参数非法、返回内容没通过校验——
  重试这些只会浪费额度并把同一个错重复 N 次。

所以这里显式做二分：

- 可重试：限流(429)、超时、连接中断、5xx、网关类临时故障
- 不可重试：认证/权限、参数非法、内容校验失败、以及**一切认不出的异常**

最后一条是刻意的：认不出就不重试（保守），宁可失败也不要无脑放大调用量。

用法::

    out = await call_with_retry(
        lambda: chain.ainvoke(payload),
        label="router.llm_route_message",
    )

`fixture` 模式不调模型，本模块在 fixture 下不会被触发。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Iterable

logger = logging.getLogger(__name__)

# 可重试异常：限流、超时、连接中断
_RETRYABLE_NAMES = (
    "ratelimit",
    "toomanyrequests",
    "timeout",
    "apiconnection",
    "connectionerror",
    "connecterror",
    "serviceunavailable",
    "overloaded",
    "internalerror",
)

# 不可重试异常：认证、权限、参数非法
_FATAL_NAMES = (
    "authentication",
    "permission",
    "unauthorized",
    "forbidden",
    "badrequest",
    "invalidrequest",
    "notfound",
    "validation",
)

# 可重试的 HTTP 状态码
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
# 明确不可重试的状态码（认证/权限/参数）
_FATAL_STATUS = frozenset({400, 401, 402, 403, 404, 405, 422})

# 默认策略：首次 + 2 次重试 = 3 次尝试；退避 1s → 3s
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_DELAYS = (1.0, 3.0)


def _status_code(exc: BaseException) -> int | None:
    """从异常里挖出 HTTP 状态码（各家 SDK 放的位置不一样）。"""
    for holder in (exc, getattr(exc, "response", None)):
        if holder is None:
            continue
        code = getattr(holder, "status_code", None)
        if isinstance(code, int):
            return code
        code = getattr(holder, "status", None)
        if isinstance(code, int):
            return code
    return None


def classify_exception(exc: BaseException) -> str:
    """返回 "retryable" 或 "fatal"。

    判定顺序：状态码 → 异常类名关键词 → 保守判 fatal。
    """
    status = _status_code(exc)
    if status is not None:
        if status in _FATAL_STATUS:
            return "fatal"
        if status in _RETRYABLE_STATUS:
            return "retryable"

    name = type(exc).__name__.lower()
    if any(key in name for key in _FATAL_NAMES):
        return "fatal"
    if any(key in name for key in _RETRYABLE_NAMES):
        return "retryable"

    # 认不出的异常不重试：重试放大不了确定性错误，只会烧额度。
    return "fatal"


async def call_with_retry(
    fn: Callable[[], Awaitable[Any]],
    *,
    label: str,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    delays: Iterable[float] = DEFAULT_DELAYS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Any:
    """执行一次异步调用，失败时按分类决定退避重试。

    - 可重试异常 → 等 `delays[i]` 秒后重试，最多 `max_attempts` 次；
    - 不可重试异常 → 立刻抛出（不做任何等待）；
    - 全部尝试失败 → 抛最后一次异常（调用方自己决定怎么处理）。
    """
    wait_times = list(delays)
    attempts = max(1, int(max_attempts))
    last: BaseException | None = None

    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except Exception as exc:  # noqa: BLE001 —— 这里就是要兜住所有异常再分类
            last = exc
            verdict = classify_exception(exc)
            if verdict == "fatal" or attempt >= attempts:
                logger.warning(
                    "retry.abort label=%s attempt=%d/%d verdict=%s error=%s",
                    label, attempt, attempts, verdict, type(exc).__name__,
                )
                raise
            delay = wait_times[min(attempt - 1, len(wait_times) - 1)] if wait_times else 0.0
            logger.warning(
                "retry.retryable label=%s attempt=%d/%d wait=%.1fs error=%s",
                label, attempt, attempts, delay, type(exc).__name__,
            )
            if delay > 0:
                await sleep(delay)

    # 理论上到不了这里（最后一次失败必然 raise），留个兜底别让类型检查报错。
    assert last is not None
    raise last
