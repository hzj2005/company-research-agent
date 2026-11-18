"""四个分栏的历史查询工具（公司概况 / 行业竞争 / 财务融资 / 新闻动态）。

设计取舍（用户 2026-11-18 拍板）：

- **按栏目拆成四个工具**：不同栏目关心的历史内容不同（财务看金额与轮次，
  行业看竞品与格局，新闻看时间线），一个「大而全」的历史工具没法表达这些差异。
- **公司在构造时绑定**：工具不接受公司参数，模型没法拿它去查别家。
  历史是「当前这家公司上次查过什么」，不是一个通用搜索。
- **返回结构化 JSON**：事实条目 + 原来源链接 + `as_of`。
  调用方拿到的是**二手结论**，只能当对照参考，不能当本次证据
  （本次证据必须来自本次检索的文档，否则 `citation_traceability` 就废了）。
- **可查更早那次**：传 `as_of` 返回该时间点之前最近的一次快照。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Iterable

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from persistence.history_store import (
    DEFAULT_HISTORY_DAYS,
    HistoryStore,
    normalize_company_key,
)

SECTION_LABELS: dict[str, str] = {
    "company": "公司概况",
    "industry": "行业竞争",
    "financial": "财务融资",
    "news": "新闻动态",
}


class HistoryQuery(BaseModel):
    """历史查询参数：可选 `as_of` 查更早那次。"""

    as_of: str | None = Field(
        default=None,
        description="可选：ISO 时间戳，返回该时间之前最近的一次历史快照",
    )


def _parse_as_of(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def make_history_tools(
    store: HistoryStore,
    *,
    company: str,
    sections: Iterable[str] | None = None,
    within_days: int = DEFAULT_HISTORY_DAYS,
) -> dict[str, StructuredTool]:
    """构造四个分栏历史工具；`sections` 限定这次能查哪些栏目。"""
    allowed = set(sections) if sections is not None else set(SECTION_LABELS)
    tools: dict[str, StructuredTool] = {}

    def _make(section: str) -> StructuredTool:
        label = SECTION_LABELS.get(section, section)

        async def _run(as_of: str | None = None) -> str:
            if section not in allowed:
                return json.dumps(
                    {"found": False, "section": section,
                     "note": f"本次没有请求「{label}」栏目"},
                    ensure_ascii=False,
                )
            hits = await store.find_sections(
                company_key=normalize_company_key(company),
                sections=[section],
                within_days=within_days,
                as_of=_parse_as_of(as_of),
            )
            record = hits.get(section)
            if not record:
                return json.dumps(
                    {"found": False, "section": section,
                     "note": f"没有查到 {company} 的「{label}」历史记录"},
                    ensure_ascii=False,
                )
            payload = record.get("payload") or {}
            facts = list(payload.get("facts") or [])
            return json.dumps(
                {
                    "found": True,
                    "section": section,
                    "label": label,
                    "company": record.get("company"),
                    "as_of": record.get("as_of"),
                    "job_id": record.get("job_id"),
                    "facts": [
                        {"claim": f.get("claim", ""), "source_url": f.get("source_url", "")}
                        for f in facts
                    ],
                    "excerpt": payload.get("excerpt", ""),
                    "note": "这是上次的结论（as_of 见上），只能作对照，不能当本次证据",
                },
                ensure_ascii=False,
            )

        return StructuredTool.from_function(
            coroutine=_run,
            name=f"history_{section}",
            description=(
                f"查询 {company} 上一次「{label}」栏目的历史结论。"
                f"返回 as_of（查询时间）、事实条目与原来源链接。"
                f"只返回 {within_days} 天内的记录；可传 as_of 查更早那次。"
            ),
            args_schema=HistoryQuery,
        )

    for section in SECTION_LABELS:
        tools[f"history_{section}"] = _make(section)
    return tools


def summarize_history_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """把工具结果压成展示/对照用的摘要。"""
    payload = hit.get("payload") or hit
    facts = payload.get("facts") or []
    return {
        "section": hit.get("section") or payload.get("section"),
        "label": SECTION_LABELS.get(
            str(hit.get("section") or payload.get("section") or ""), ""
        ),
        "as_of": hit.get("as_of"),
        "job_id": hit.get("job_id"),
        "company": hit.get("company"),
        "facts": facts,
        "fact_count": len(facts),
        "excerpt": payload.get("excerpt", ""),
    }
