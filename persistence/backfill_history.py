"""把库里已有的历史报告**回填**成分栏快照。

    uv run python -m persistence.backfill_history

为什么需要回填：`section_snapshots` 是 R8-P9 新加的表，之前的 29 份报告
（字节跳动 / Notion / Meta / Stripe…）都只存在 `reports` 里。新表要是空的，
「上次查过什么」就永远问不出来——历史明明在那儿。

回填做的事：把每份历史报告按 `## 标题` 切段，切出来的每段存成一条快照。
只有切得出栏目的才存（切不出说明格式不对，宁可不存也不要存错栏目）。

幂等：同一 (job_id, section) 重复跑会覆盖，不会产生重复行。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from config.loader import get_settings, resolve_postgres_dsn
from persistence.history_store import (
    PostgresHistoryStore,
    build_snapshot,
    normalize_company_key,
    slice_report_sections,
)

logger = logging.getLogger(__name__)


async def backfill(dsn: str) -> dict[str, Any]:
    from psycopg.rows import dict_row
    import psycopg

    settings = get_settings()
    headings = dict(zip(settings.graph.sections, settings.report.headings))

    async with await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row) as conn:
        cur = await conn.execute(
            "select j.job_id, j.company, r.report, j.created_at"
            " from jobs j join reports r on r.job_id = j.job_id"
            " where j.status = 'completed' order by j.created_at"
        )
        rows = await cur.fetchall()

    from persistence.job_store import PostgresJobStore

    job_store = await PostgresJobStore(dsn).open()
    try:
        history = PostgresHistoryStore(job_store.pool)
        written = 0
        jobs = 0
        for row in rows:
            report = str(row["report"] or "")
            slices = slice_report_sections(report, headings)
            if not slices:
                continue
            jobs += 1
            marker_urls = _marker_urls(report)
            for key, excerpt in slices.items():
                facts = _facts_from_excerpt(excerpt, marker_urls)
                payload = build_snapshot(
                    {"key": key, "status": "ok", "facts": facts, "conflicts": []},
                    excerpt,
                )
                written += await history.save_sections(
                    job_id=str(row["job_id"]),
                    company=str(row["company"]),
                    sections=[{"key": key, "status": "ok", "facts": facts, "conflicts": []}],
                    excerpts={key: excerpt},
                    # as_of 必须是**那次调研的时间**，不是回填时间：
                    # 「上次查于什么时候」是给用户看的，写成回填时间就是假的。
                    as_of=row["created_at"],
                )
        return {"jobs": jobs, "snapshots": written, "reports": len(rows)}
    finally:
        await job_store.close()


def _marker_urls(report: str) -> dict[str, str]:
    """从报告末尾的 References 里取 `[n] → URL`。

    历史报告里的编号只在那份报告内部有效，但 URL 是真的——把编号换回 URL，
    「看上次结论」才能点回当时的来源。
    """
    import re

    out: dict[str, str] = {}
    for match in re.finditer(r"^\[(\d+)\]\s+(.+?)\s+—\s+(\S+)\s*$", report, re.MULTILINE):
        out[match.group(1)] = match.group(3)
    return out


def _facts_from_excerpt(
    excerpt: str, marker_urls: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """从历史报告的栏目切片里还原事实条目。

    只取正文里的 `- ` 条目；`[n]` 换成当时的 URL（编号本身作废——那是那份报告
    内部的编号，在新报告里对不上）。
    """
    import re

    urls = marker_urls or {}
    facts: list[dict[str, Any]] = []
    for line in excerpt.splitlines():
        if not line.startswith("- "):
            continue
        marker = re.search(r"\s*\[(\d+)\]\s*$", line)
        claim = re.sub(r"\s*\[\d+\]\s*$", "", line[2:]).strip()
        if not claim:
            continue
        facts.append(
            {
                "claim": claim,
                "source_url": urls.get(marker.group(1), "") if marker else "",
                "confidence": 0.0,
            }
        )
    return facts


def main() -> int:
    from persistence.pg_compat import ensure_selector_policy

    print(f"[回填] 事件循环：{ensure_selector_policy()}")
    settings = get_settings()
    dsn = resolve_postgres_dsn(settings)
    result = asyncio.run(backfill(dsn))
    print(
        f"[回填] 扫描 {result['reports']} 份报告，写入 {result['snapshots']} 条快照"
        f"（覆盖 {result['jobs']} 个任务）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
