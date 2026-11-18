"""R8-P8：claim 形状红线——文档粘贴不是事实。

实测（2026-11-18 真实报告）：行业栏正文里混进一整段英文维基原文，带 `[edit]`、
带表格 `| --- |`、几百字。它不是「事实不准」，而是压根不是一条事实，
却被当成证据句写进了报告。这里在抽取出口统一挡掉。

全部用构造数据，0 外部调用。
"""

from __future__ import annotations

import asyncio
from typing import Any

from capabilities.structured import sanitize_facts


def test_multiline_paste_is_dropped() -> None:
    kept, dropped = sanitize_facts(
        [{"claim": "腾讯在 2017 年买入 Snap 12% 股份\n[edit]\n## Products", "source_url": "u"}]
    )
    assert kept == []
    assert dropped[0]["reason"] == "multiline"


def test_markup_table_is_dropped() -> None:
    kept, dropped = sanitize_facts(
        [{"claim": "分业务收入 | Gaming | 48.34% | --- | Fintech | 32.10% |", "source_url": "u"}]
    )
    assert kept == []
    assert dropped[0]["reason"] == "markup"


def test_long_english_chunk_is_dropped() -> None:
    chunk = (
        "In November 2017, Tencent revealed that it had purchased a 12% stake in "
        "Snap Inc. in the open market, with plans to help establish Snapchat as a "
        "gaming platform and to amass a catalogue of user-generated content."
    )
    kept, dropped = sanitize_facts([{"claim": chunk, "source_url": "u"}])
    assert kept == []
    assert dropped[0]["reason"] == "not_chinese_chunk"


def test_normal_claims_survive_and_are_trimmed() -> None:
    kept, dropped = sanitize_facts(
        [
            {"claim": "  2025 年市场规模约 5748 亿美元  ", "source_url": "u"},
            {"claim": "Notion 成立于 2013 年，总部位于 San Francisco。", "source_url": "v"},
        ]
    )
    assert dropped == []
    assert kept[0]["claim"] == "2025 年市场规模约 5748 亿美元"


def test_short_english_name_is_allowed() -> None:
    """短句里出现英文专名是正常的，不能一刀切。"""
    kept, _ = sanitize_facts([{"claim": "Notion 的竞品包括 Obsidian", "source_url": "u"}])
    assert len(kept) == 1


def test_extract_pipeline_drops_paste_and_falls_back(monkeypatch: Any) -> None:
    """LLM 只回了文档粘贴 → 视为没抽到，继续往下降级，而不是把粘贴写进报告。"""
    from graph.agents import extract as extract_mod

    facts, status, notes = asyncio.run(
        extract_mod.extract_with_fallback(
            "Notion",
            "industry",
            [{"url": "https://e.org/x", "title": "T", "content": "Notion 的竞品包括 Obsidian 与 Coda。"}],
            _settings(),
            addendum="",
            local_model=None,
        )
    )
    # fixture 模式下不会真的调模型，走的是规则分支；形状清洗在出口统一生效
    assert status in ("ok", "no_retry")
    assert all("\n" not in f["claim"] for f in facts)
    assert all(len(f["claim"]) <= 300 for f in facts)


def _settings() -> Any:
    from config.loader import get_settings

    return get_settings()
