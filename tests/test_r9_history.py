"""R8-P9：历史快照 + 分栏历史工具 + 「先问用户」链路。

覆盖用户 2026-11-18 拍板的四条约定：
1. 历史按**公司 + 栏目**匹配，窗口 30 天；
2. 公司名要归一化（字节跳动 / 字节跳动有限公司 / ByteDance Inc. 是一家）；
3. 命中历史时 `/chat` 先问，**不建任务**；
4. 历史只是对照：不进 facts、不进 References、不占 `[n]` 编号。

全部用内存存储，0 外部调用、0 检索额度。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

import application
from config.loader import get_settings
from graph.agents.history_tools import make_history_tools, summarize_history_hit
from graph.nodes.assemble import assemble_report
from graph.nodes.history import make_history_node
from persistence.history_store import (
    MemoryHistoryStore,
    normalize_company_key,
    slice_report_sections,
)

HEADINGS = {"company": "公司概况", "industry": "行业概况", "financial": "财务概况", "news": "新闻动态"}


def _section(key: str, claim: str = "示例结论") -> dict[str, Any]:
    return {
        "key": key,
        "status": "ok",
        "facts": [{"claim": claim, "source_url": "https://e.org/a", "confidence": 0.9}],
        "conflicts": [],
        "references": {"https://e.org/a": {"title": "A", "score": 1.0}},
    }


# ----------------------------------------------------------- 公司名归一化 ---

def test_company_key_normalizes_suffixes() -> None:
    assert normalize_company_key("字节跳动") == normalize_company_key("字节跳动有限公司")
    assert normalize_company_key("ByteDance Inc.") == normalize_company_key("ByteDance")
    assert normalize_company_key("  字节跳动  ") == "字节跳动"


def test_different_companies_stay_different() -> None:
    assert normalize_company_key("字节跳动") != normalize_company_key("腾讯")


# ----------------------------------------------------------- 报告切片 ---

def test_report_is_sliced_by_section_heading() -> None:
    report = (
        "# X 研究报告\n\n## 公司概况\n\n- A。 [1]\n\n"
        "## 财务概况\n\n- B。 [2]\n\n## References\n\n[1] u1\n[2] u2\n"
    )
    out = slice_report_sections(report, HEADINGS)
    assert "A。" in out["company"]
    assert "B。" in out["financial"]
    assert "References" not in out["financial"], "引用清单不能混进栏目切片"


# ----------------------------------------------------------- 存储层 ---

def _store_with_history(company: str = "字节跳动", days_ago: int = 1) -> MemoryHistoryStore:
    store = MemoryHistoryStore()
    store._records.append(  # 直接塞一条，带上时间
        {
            "job_id": "job-1",
            "company": company,
            "company_key": normalize_company_key(company),
            "section": "financial",
            "as_of": datetime.now(timezone.utc) - timedelta(days=days_ago),
            "payload": {
                "section": "financial",
                "status": "ok",
                "facts": [{"claim": "上次估值 5500 亿美元", "source_url": "https://e.org/x", "confidence": 0.9}],
                "conflicts": [],
                "excerpt": "## 财务概况\n\n- 上次估值 5500 亿美元\n",
            },
        }
    )
    return store


def test_history_matches_same_company_and_section() -> None:
    store = _store_with_history()
    hit = asyncio.run(
        store.find_sections(company_key=normalize_company_key("字节跳动有限公司"), sections=["financial"])
    )
    assert "financial" in hit
    assert hit["financial"]["payload"]["facts"][0]["claim"] == "上次估值 5500 亿美元"


def test_history_outside_window_is_ignored() -> None:
    store = _store_with_history(days_ago=45)
    hit = asyncio.run(
        store.find_sections(company_key=normalize_company_key("字节跳动"), sections=["financial"])
    )
    assert hit == {}, "超过窗口的历史不该拿出来问用户"


def test_history_of_other_section_is_not_returned() -> None:
    store = _store_with_history()
    hit = asyncio.run(
        store.find_sections(company_key=normalize_company_key("字节跳动"), sections=["news"])
    )
    assert hit == {}


# ----------------------------------------------------------- 四个工具 ---

def test_four_history_tools_exist() -> None:
    tools = make_history_tools(_store_with_history(), company="字节跳动")
    assert set(tools) == {
        "history_company", "history_industry", "history_financial", "history_news",
    }


def test_tool_is_bound_to_company_and_cannot_query_others() -> None:
    """工具不接受公司参数：模型没法拿它去查别家。"""
    tools = make_history_tools(_store_with_history(), company="字节跳动")
    out = json.loads(asyncio.run(tools["history_financial"].ainvoke({})))
    assert out["found"] is True
    assert out["company"] == "字节跳动"

    other = make_history_tools(_store_with_history(), company="腾讯")["history_financial"]
    out_other = json.loads(asyncio.run(other.ainvoke({})))
    assert out_other["found"] is False, "别家公司的历史不该被查到"


def test_tool_returns_not_found_as_structured_result() -> None:
    tools = make_history_tools(_store_with_history(), company="字节跳动")
    out = json.loads(asyncio.run(tools["history_news"].ainvoke({})))
    assert out["found"] is False
    assert "没有查到" in out["note"]


def test_tool_respects_requested_sections() -> None:
    tools = make_history_tools(_store_with_history(), company="字节跳动", sections=["news"])
    out = json.loads(asyncio.run(tools["history_financial"].ainvoke({})))
    assert out["found"] is False


# ----------------------------------------------------------- 图内节点 ---

def test_history_node_is_noop_unless_enabled() -> None:
    node = make_history_node(get_settings(), store=_store_with_history())
    out = asyncio.run(node({"company": "字节跳动", "requested_sections": ["financial"]}))
    assert out == {}, "没开 history_enabled 时必须逐字不变"


def test_history_node_fills_context_when_enabled() -> None:
    node = make_history_node(get_settings(), store=_store_with_history())
    out = asyncio.run(
        node(
            {
                "company": "字节跳动",
                "requested_sections": ["financial"],
                "history_enabled": True,
            }
        )
    )
    assert "financial" in out["history_context"]
    assert out["history_context"]["financial"]["facts"][0]["claim"].startswith("上次估值")


# ----------------------------------------------------------- 渲染契约 ---

def test_history_block_renders_without_citation_numbers() -> None:
    """历史对照块不能带 [n]，也不能把来源混进 References。"""
    settings = get_settings()
    context = {
        "financial": {
            "label": "财务融资",
            "as_of": "2026-11-16T05:22:20+00:00",
            "facts": [{"claim": "上次估值 5500 亿美元", "source_url": "https://old.example/x"}],
        }
    }
    report, _ = assemble_report(
        "字节跳动", [_section("financial")], settings, history_context=context
    )
    assert "历史对照" in report
    assert "上次估值 5500 亿美元" in report
    refs = report.split("## References")[1]
    assert "old.example" not in refs, "历史来源不进本次 References"
    assert "[1]" in refs and "old.example" not in report


# ----------------------------------------------------------- /chat 链路 ---

@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch):
    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(application, "process_research", _noop)
    # 用 with 才会跑 lifespan（历史存储在那儿初始化）
    with TestClient(application.app) as client:
        yield client


def _seed_history() -> None:
    store = application.history_store
    assert store is not None
    asyncio.run(
        store.save_sections(
            job_id="job-old",
            company="字节跳动",
            sections=[_section("financial", "上次估值 5500 亿美元")],
            excerpts={"financial": "## 财务概况\n\n- 上次估值 5500 亿美元\n"},
        )
    )


def test_chat_offers_history_without_creating_job(client: TestClient) -> None:
    _seed_history()
    body = client.post("/chat", json={"message": "字节跳动的财务"}).json()
    assert body["type"] == "history_offer"
    assert body["company"] == "字节跳动"
    assert body["options"][0]["choice"] == "show_history"
    assert "job_id" not in body, "问历史的时候不该建任务、不该花额度"


def test_chat_show_history_returns_previous_result(client: TestClient) -> None:
    _seed_history()
    offer = client.post("/chat", json={"message": "字节跳动的财务"}).json()
    body = client.post(
        "/chat",
        json={
            "message": "看上次结论",
            "thread_id": offer["thread_id"],
            "choice": "show_history",
        },
    ).json()
    assert body["type"] == "history"
    assert body["history"][0]["section"] == "financial"
    assert body["history"][0]["facts"][0]["claim"] == "上次估值 5500 亿美元"
    assert "job_id" not in body, "看历史不该建任务"


def test_chat_refresh_runs_with_history_context(client: TestClient) -> None:
    _seed_history()
    offer = client.post("/chat", json={"message": "字节跳动的财务"}).json()
    body = client.post(
        "/chat",
        json={
            "message": "重新调研",
            "thread_id": offer["thread_id"],
            "choice": "refresh",
        },
    ).json()
    assert body["type"] == "accepted"
    assert body["history"] is True, "重新调研时要带上历史对照"
    assert body["sections"] == ["financial"]


def test_chat_without_history_runs_directly(client: TestClient) -> None:
    body = client.post("/chat", json={"message": "某家没有历史的公司 的财务"}).json()
    assert body["type"] in ("accepted", "clarify")
    if body["type"] == "accepted":
        assert body["history"] is False
        assert "job_id" in body


def test_history_offer_is_asked_once_per_company_and_sections(client: TestClient) -> None:
    """同一组（公司 + 栏目）只问一次，别反复拦用户。"""
    _seed_history()
    first = client.post("/chat", json={"message": "字节跳动的财务"}).json()
    assert first["type"] == "history_offer"
    second = client.post(
        "/chat",
        json={"message": "字节跳动的财务", "thread_id": first["thread_id"]},
    ).json()
    assert second["type"] == "accepted", "问过一次就该放行，不能反复拦"
