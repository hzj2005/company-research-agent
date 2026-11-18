"""模型分档与重试接线的测试（0 外部调用）。

守住两条容易在重构中被改错的约定：
1. **任务分档**：意图路由走便宜档（router），实体归属判定走主模型
   （briefing）——后者错杀会直接丢事实，不能用便宜档。
2. **重试接线**：模型调用点真的套了退避重试，限流时不会直接失败。
"""

from __future__ import annotations

import pytest

import capabilities.llm as llm_mod
from langchain_core.runnables import RunnableLambda
from capabilities.llm import make_chat_model
from config.loader import LLMCredentials, load_settings
from pydantic import SecretStr
from types import SimpleNamespace


def _settings(**env: str):
    return load_settings(environ=env)


def test_router_role_defaults_to_primary_model() -> None:
    """router 没单独配模型 → 跟随主模型（既有行为不变）。"""
    s = _settings(LLM_MODEL="qwen-plus")
    assert s.models.roles["router"] == ""
    assert s.models.primary_role == "research"
    creds = LLMCredentials(
        provider="dashscope", api_key=SecretStr("k"), base_url=None
    )
    model = make_chat_model(s, "router", credentials=creds)
    assert model.model_name == "qwen-plus"


def test_router_role_can_point_to_cheaper_model() -> None:
    """配了 LLM_MODEL_ROUTER → router 用便宜模型，其余角色不受影响。"""
    s = _settings(LLM_MODEL="qwen-plus", LLM_MODEL_ROUTER="qwen-flash")
    creds = LLMCredentials(
        provider="dashscope", api_key=SecretStr("k"), base_url=None
    )
    assert make_chat_model(s, "router", credentials=creds).model_name == "qwen-flash"
    assert make_chat_model(s, "research", credentials=creds).model_name == "qwen-plus"


def test_unknown_role_still_raises() -> None:
    """未知角色必须立刻报错，不静默降级。"""
    with pytest.raises(ValueError):
        make_chat_model(_settings(LLM_MODEL="qwen-plus"), "no_such_role")


def test_router_node_uses_router_role(monkeypatch: pytest.MonkeyPatch) -> None:
    """意图路由走 router 档（可便宜）。"""
    from graph.nodes import router as router_mod

    used: list[str] = []

    async def _fake_invoke(payload):  # type: ignore[no-untyped-def]
        return {"company": "字节跳动", "sections": ["news"]}

    class _Model:
        def with_structured_output(self, schema, method=None):  # type: ignore[no-untyped-def]
            return RunnableLambda(_fake_invoke)

    def fake_make(settings, role, **kwargs):  # type: ignore[no-untyped-def]
        used.append(role)
        return _Model()

    monkeypatch.setattr(llm_mod, "make_chat_model", fake_make)

    import asyncio

    out = asyncio.run(
        router_mod.llm_route_message("字节跳动的新闻", "", _settings(LLM_MODEL="qwen-plus"))
    )
    assert out.company == "字节跳动"
    assert used == ["router"]


def test_entity_filter_stays_on_primary_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """实体归属判定必须留在主模型档。

    2026-11-18 实测：换便宜档后，同一篇真实相关的公告被判成 `different`
    而被剔除，直接丢了 2 条事实。错杀的代价高于省钱，所以这档不动。
    """
    from capabilities import entity_filter as ef_mod

    used: list[str] = []

    async def _fake_invoke(payload):  # type: ignore[no-untyped-def]
        # 代码读的是 out.verdicts（属性），所以这里要给带属性的对象
        return SimpleNamespace(verdicts=[SimpleNamespace(index=1, verdict="same")])

    class _Model:
        def with_structured_output(self, schema, method=None):  # type: ignore[no-untyped-def]
            return RunnableLambda(_fake_invoke)

    def fake_make(settings, role, **kwargs):  # type: ignore[no-untyped-def]
        used.append(role)
        return _Model()

    monkeypatch.setattr(llm_mod, "make_chat_model", fake_make)

    import asyncio

    docs = [{"url": "https://e.org/a", "title": "t"}]
    out = asyncio.run(
        ef_mod.judge_entities_batch("字节跳动", docs, _settings(LLM_MODEL="qwen-plus"))
    )
    assert out == {0: "same"}
    assert used == ["briefing"], "实体判定不许用便宜档"


def test_router_call_retries_on_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """限流 → 退避重试 → 成功，而不是直接失败。"""
    from graph.nodes import router as router_mod

    calls = {"n": 0}

    async def _fake_invoke(payload):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 1:
            raise _RateLimited()
        return {"company": "字节跳动", "sections": ["news"]}

    class _Model:
        def with_structured_output(self, schema, method=None):  # type: ignore[no-untyped-def]
            return RunnableLambda(_fake_invoke)

    monkeypatch.setattr(llm_mod, "make_chat_model", lambda *a, **k: _Model())

    import asyncio

    out = asyncio.run(
        router_mod.llm_route_message("字节跳动的新闻", "", _settings(LLM_MODEL="qwen-plus"))
    )
    assert out.company == "字节跳动"
    assert calls["n"] == 2, "限流后应重试一次并成功"


class _RateLimited(Exception):
    status_code = 429
