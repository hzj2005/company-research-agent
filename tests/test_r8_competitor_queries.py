"""R8-P7：竞品第二阶段的三个坑（2026-11-18 实机暴露）。

真实跑「字节跳动的行业竞争」时，第二阶段花了 6 credits 抓回腾讯云/百度云的
VPS 价目表和 SEO 指南，而矩阵根本没渲染。三个原因各有一条测试：

1. 候选名被切坏（`阿里巴巴等本`）→ query 直接错；
2. 查询模板写死 SaaS 口径（`pricing features positioning`），平台型公司不适用；
3. `features.postprocess` 默认关，矩阵不渲染，钱白花。

全部纯规则/构造数据，0 外部调用。
"""

from __future__ import annotations

from capabilities.postprocess import _detect_competitors
from graph.agents.industry.nodes import _query_profile, competitor_queries
from graph.contracts import Fact
from graph.nodes.assemble import assemble_report
from config.loader import apply_overrides, get_settings


def _fact(claim: str, url: str = "https://e.org/x") -> Fact:
    return Fact(claim=claim, source_url=url, confidence=0.9)


# --------------------------------------------------------- 候选名清洗 ---

def test_etc_list_is_split_into_real_names() -> None:
    """「腾讯、百度、阿里巴巴等本土互联网巨头」只该抽三个名字。"""
    facts = [
        _fact("字节跳动在中国国内的主要竞争对手是腾讯、百度、阿里巴巴等本土互联网巨头")
    ]
    names = [c.name for c in _detect_competitors(facts)]
    assert names == ["腾讯", "百度", "阿里巴巴"]
    assert not [n for n in names if "等" in n or "巨头" in n]


def test_generic_phrase_is_not_taken_as_name() -> None:
    """描述性短语（互联网巨头/公司/平台）不是公司名。"""
    facts = [_fact("主要竞争对手是本土互联网巨头和各类公司")]
    assert _detect_competitors(facts) == []


# --------------------------------------------------------- 查询口径 ---

def test_platform_industry_queries_are_not_saas_flavoured() -> None:
    state = {"facts": [{"claim": "字节跳动的核心市场是全球数字广告，用户规模庞大", "source_url": "u"}]}
    assert _query_profile(state) == "platform"
    queries = competitor_queries(["腾讯", "百度"], "platform")
    assert queries == [
        "腾讯 market share revenue users competition",
        "百度 market share revenue users competition",
    ]
    assert all("pricing" not in q for q in queries)


def test_saas_industry_keeps_pricing_template() -> None:
    state = {"facts": [{"claim": "Notion 提供订阅制工作区，含免费版与付费版", "source_url": "u"}]}
    assert _query_profile(state) == "saas"
    assert competitor_queries(["Figma"], "saas") == ["Figma pricing features positioning"]


def test_candidate_name_with_etc_suffix_is_cleaned_before_query() -> None:
    """兜底：就算上游漏了脏名字，拼 query 前也要切掉「等…」。"""
    assert competitor_queries(["阿里巴巴等本土互联网巨头"], "platform") == [
        "阿里巴巴 market share revenue users competition"
    ]


# --------------------------------------------------------- 矩阵渲染 ---

_HEADINGS = ["公司概况", "行业概况", "财务概况", "新闻动态"]


def _industry_section(cells: list[dict]) -> dict:
    return {
        "key": "industry",
        "heading": "行业概况",
        "facts": [{"claim": "市场规模在 2025 年达到 100 亿美元", "source_url": "https://e.org/m"}],
        "status": "ok",
        "conflicts": [],
        "references": {"https://e.org/m": {"title": "M", "score": 1.0}},
        "analysis": {
            "competitors": [{"name": "腾讯", "tier": "direct"}],
            "comparison_matrix": {"company": "字节跳动", "cells": cells, "missing": []},
        },
    }


def test_matrix_renders_only_when_subjects_differ() -> None:
    """同一句话同时提到两家，不算对比——两行一样的文字是噪声。"""
    settings = apply_overrides(get_settings(), {"features.postprocess": True})
    cells = [
        {"dimension": "竞争格局", "company": "字节跳动", "text": "腾讯与字节跳动互为对手", "source_url": "https://e.org/m"},
        {"dimension": "竞争格局", "company": "腾讯", "text": "腾讯与字节跳动互为对手", "source_url": "https://e.org/m"},
    ]
    report, _ = assemble_report("字节跳动", [_industry_section(cells)], settings)
    assert "对比（竞争格局）" not in report


def test_matrix_renders_distinct_cells_as_quote_block() -> None:
    settings = apply_overrides(get_settings(), {"features.postprocess": True})
    cells = [
        {"dimension": "市场规模", "company": "字节跳动", "text": "字节跳动广告收入 300 亿美元", "source_url": "https://e.org/m"},
        {"dimension": "市场规模", "company": "腾讯", "text": "腾讯广告收入 200 亿美元", "source_url": "https://e.org/m"},
    ]
    report, _ = assemble_report("字节跳动", [_industry_section(cells)], settings)
    line = next(ln for ln in report.splitlines() if ln.startswith("> 对比（市场规模）"))
    assert "字节跳动：字节跳动广告收入 300 亿美元" in line
    assert "腾讯：腾讯广告收入 200 亿美元" in line
    assert "[1]" in line, "矩阵里的每一格都要带引用编号"


def test_matrix_prefers_sentence_about_one_subject() -> None:
    """一句「字节跳动的对手是腾讯、百度」不该被三个主体共用。"""
    from capabilities.postprocess import industry_postprocess

    facts = [
        _fact("字节跳动在国内的主要竞争对手是腾讯、百度、阿里巴巴等巨头", "https://e.org/a"),
        _fact("腾讯 2024 年广告收入约 1200 亿元人民币，市场规模领先", "https://e.org/b"),
        _fact("阿里巴巴 2024 年广告收入约 800 亿元人民币，市场规模第二", "https://e.org/c"),
    ]
    out = industry_postprocess(facts, company="字节跳动")
    cells = out["comparison_matrix"]["cells"]
    tencent = [c for c in cells if c["company"] == "腾讯"]
    assert tencent and tencent[0]["text"].startswith("腾讯 2024 年"), "应优先用只讲腾讯的那句"


def test_shared_sentence_is_rendered_once() -> None:
    """三格共用同一句时，只渲染一格；两格相同的那格被丢掉后不足两格就不画。"""
    settings = apply_overrides(get_settings(), {"features.postprocess": True})
    cells = [
        {"dimension": "竞争格局", "company": "字节跳动", "text": "字节跳动的内部竞品包括今日头条和西瓜视频", "source_url": "https://e.org/m"},
        {"dimension": "竞争格局", "company": "今日头条", "text": "字节跳动的内部竞品包括今日头条和西瓜视频", "source_url": "https://e.org/m"},
        {"dimension": "竞争格局", "company": "西瓜视频", "text": "字节跳动的内部竞品包括今日头条和西瓜视频", "source_url": "https://e.org/m"},
    ]
    report, _ = assemble_report("字节跳动", [_industry_section(cells)], settings)
    assert "对比（竞争格局）" not in report, "三行一模一样的文字不算对比"


def test_industry_category_words_are_not_competitors() -> None:
    """「跨内容、电商与 AI 多领域」里的 电商/AI 是类目词，不是竞品名。"""
    facts = [
        _fact("字节跳动的主要竞争对手是腾讯、百度、阿里巴巴等拥有庞大用户基础并跨内容、电商与 AI 多领域提供服务的本土互联网巨头")
    ]
    names = [c.name for c in _detect_competitors(facts)]
    assert "电商" not in names and "AI" not in names
    assert names[:3] == ["腾讯", "百度", "阿里巴巴"]
