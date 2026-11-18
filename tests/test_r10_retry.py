"""业务级重试模块的单元测试（0 外部调用、0 额度消耗）。

覆盖三件事：
1. 异常分类：限流/超时该重试，认证/参数非法不该重试，认不出的不重试；
2. 重试行为：该重试的会退避后重试并最终返回成功；
3. 不该重试的立刻抛出，不浪费任何一次额外调用。
"""

from __future__ import annotations

import asyncio

import pytest

from capabilities.retry import call_with_retry, classify_exception


class _Status(Exception):
    """带 HTTP 状态码的异常（模拟各家 SDK 的 status_code 字段）。"""

    def __init__(self, code: int) -> None:
        super().__init__(f"status {code}")
        self.status_code = code


class _RateLimitError(Exception):
    pass


class _APITimeoutError(Exception):
    pass


class _AuthenticationError(Exception):
    pass


class _Weird(Exception):
    pass


@pytest.mark.parametrize(
    "exc,expected",
    [
        (_Status(429), "retryable"),
        (_Status(500), "retryable"),
        (_Status(502), "retryable"),
        (_Status(503), "retryable"),
        (_Status(400), "fatal"),
        (_Status(401), "fatal"),
        (_Status(403), "fatal"),
        (_Status(404), "fatal"),
        (_RateLimitError(), "retryable"),
        (_APITimeoutError(), "retryable"),
        (TimeoutError(), "retryable"),
        (ConnectionError(), "retryable"),
        (_AuthenticationError(), "fatal"),
        (ValueError("内容校验没过"), "fatal"),
        (_Weird(), "fatal"),
    ],
)
def test_classify_exception(exc: Exception, expected: str) -> None:
    assert classify_exception(exc) == expected


def test_status_code_inside_response_is_found() -> None:
    """有些 SDK 把状态码放在 exc.response.status_code 里，也要认出来。"""

    class _Resp(Exception):
        pass

    resp = _Resp()
    resp.status_code = 429  # type: ignore[attr-defined]
    exc = _Resp()
    exc.response = resp  # type: ignore[attr-defined]
    assert classify_exception(exc) == "retryable"


def test_retryable_error_is_retried_and_succeeds() -> None:
    """第一次限流 → 等一下 → 第二次成功。"""
    waited: list[float] = []
    calls = {"n": 0}

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    async def flaky() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _Status(429)
        return "ok"

    out = asyncio.run(call_with_retry(flaky, label="t", sleep=fake_sleep))
    assert out == "ok"
    assert calls["n"] == 2
    assert waited == [1.0], "第一次退避应是 1 秒"


def test_fatal_error_is_raised_immediately() -> None:
    """认证失败不该重试：一次都不多试。"""
    calls = {"n": 0}

    async def bad() -> str:
        calls["n"] += 1
        raise _Status(401)

    with pytest.raises(_Status):
        asyncio.run(call_with_retry(bad, label="t"))
    assert calls["n"] == 1, "不可重试的错误必须立刻抛出"


def test_all_attempts_fail_raises_last_error() -> None:
    """一直限流 → 用尽次数后抛出最后一次的异常。"""
    waited: list[float] = []
    calls = {"n": 0}

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    async def always_rate_limited() -> str:
        calls["n"] += 1
        raise _Status(429)

    with pytest.raises(_Status):
        asyncio.run(call_with_retry(always_rate_limited, label="t", sleep=fake_sleep))
    assert calls["n"] == 3, "默认 1 次 + 2 次重试"
    assert waited == [1.0, 3.0], "退避序列 1s → 3s"


def test_unknown_error_is_not_retried() -> None:
    """认不出的异常按 fatal 处理：不放大调用量。"""
    calls = {"n": 0}

    async def weird() -> str:
        calls["n"] += 1
        raise _Weird()

    with pytest.raises(_Weird):
        asyncio.run(call_with_retry(weird, label="t"))
    assert calls["n"] == 1


def test_success_returns_without_delay() -> None:
    """成功路径不该有任何等待。"""
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    async def ok() -> str:
        return "fine"

    assert asyncio.run(call_with_retry(ok, label="t", sleep=fake_sleep)) == "fine"
    assert waited == []
