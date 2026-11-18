"""历史快照存储：把每次调研的**分栏结论**存下来，供下次查询时回顾。

为什么单独一张表，而不是复用 `reports`：
- `reports` 存整份报告，「上次的财务结论」要从 Markdown 里按 `## 标题` 切，
  切错了就是给用户看错栏目；
- 快照存的是结构化事实（claim + 原 source_url + 冲突标注）+ 该栏的报告切片，
  展示时不用再解析 Markdown。

三个必须记住的边界：

1. **公司名要归一化**：`字节跳动` / `字节跳动有限公司` / `ByteDance Inc.` 是同一家，
   不归一化就会出现「明明查过却说没有历史」。
2. **快照只是二手结论**：它是上次抽取的结果，不是本次检索到的证据。
   所以历史内容**不进 facts、不进 References、不占 `[n]` 编号**，
   只作为「历史对照（as_of）」块出现在报告里。
3. **查不到就说查不到**：表不存在、连接失败一律按「没有历史」处理并告警，
   绝不让历史功能把主流程拖挂。
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol

from persistence.job_store import _retry_once

logger = logging.getLogger(__name__)

HISTORY_TABLE = "section_snapshots"

# 历史窗口：多久以内的历史才值得问用户「要看上次吗」
DEFAULT_HISTORY_DAYS = 30

HISTORY_SCHEMA_SQL = f"""
create table if not exists {HISTORY_TABLE} (
    job_id     text not null,
    company    text not null,
    company_key text not null,
    section    text not null,
    as_of      timestamptz not null default now(),
    payload    jsonb not null default '{{}}'::jsonb,
    created_at timestamptz not null default now(),
    primary key (job_id, section)
);
create index if not exists {HISTORY_TABLE}_lookup_idx
    on {HISTORY_TABLE} (company_key, section, as_of desc);
"""


# ---------------------------------------------------------------- 公司名归一化

# 公司常见后缀：比较时要去掉，否则「字节跳动有限公司」和「字节跳动」算两家。
# 注意顺序：长的在前（先剥 "co., ltd." 再剥 "ltd."）。
_COMPANY_SUFFIXES: tuple[str, ...] = (
    "co., ltd.", "co.,ltd.", "co., ltd", "corporation", "corp.", "corp",
    "limited", "holdings", "holdings.", "company", "incorporated", "inc.",
    "group", "gmbh", "s.a.", "s.a", "ltd.", "ltd", "llc", "plc", "pte.", "pte",
    "有限公司", "股份有限公司", "有限责任公司", "集团", "科技", "公司",
)


def normalize_company_key(company: str) -> str:
    """把公司名归一化成比较用的 key：去后缀、去标点、转小写。

    `字节跳动有限公司` → `字节跳动`；`ByteDance Inc.` → `bytedance`。
    """
    key = unicodedata.normalize("NFKC", str(company or "")).strip().lower()
    changed = True
    while changed:
        changed = False
        for suffix in _COMPANY_SUFFIXES:
            if key.endswith(suffix) and len(key) > len(suffix) + 1:
                key = key[: -len(suffix)].strip()
                changed = True
    # 只保留字母数字与汉字，其余（空格、标点、括号）全部去掉
    return re.sub(r"[^0-9a-z\u4e00-\u9fa5]+", "", key)


# ---------------------------------------------------------------- 报告切片

def slice_report_sections(
    report: str, headings: dict[str, str]
) -> dict[str, str]:
    """把报告 Markdown 按 `## 标题` 切成「栏目标题 → 该栏目原文」。

    `headings` 是 {section_key: 标题}（来自 settings.report.headings）。
    切不出来就返回空 dict——宁可没有切片，也不要切错栏目。
    """
    if not report:
        return {}
    title_to_key = {str(title).strip(): key for key, title in headings.items()}
    out: dict[str, str] = {}
    current_key: str | None = None
    buffer: list[str] = []
    for line in report.splitlines():
        if line.startswith("## "):
            if current_key:
                out[current_key] = "\n".join(buffer).strip()
            title = line[3:].strip()
            current_key = title_to_key.get(title)
            buffer = [line]
            continue
        if current_key:
            buffer.append(line)
    if current_key:
        out[current_key] = "\n".join(buffer).strip()
    return {key: value for key, value in out.items() if value}


# ---------------------------------------------------------------- 快照结构

def build_snapshot(
    section: dict[str, Any], excerpt: str = ""
) -> dict[str, Any]:
    """把子图产出的栏目段落整理成可存可读的快照 payload。"""
    facts = []
    for fact in section.get("facts") or []:
        facts.append(
            {
                "claim": str(fact.get("claim") or ""),
                "source_url": str(fact.get("source_url") or ""),
                "confidence": float(fact.get("confidence", 0) or 0),
            }
        )
    return {
        "section": str(section.get("key") or section.get("section") or ""),
        "status": str(section.get("status") or "ok"),
        "facts": facts,
        "conflicts": list(section.get("conflicts") or []),
        "excerpt": excerpt,
    }


# ---------------------------------------------------------------- 存储接口

class HistoryStore(Protocol):
    """历史快照存储接口（内存版 / Postgres 版都遵守它）。

    调用方只认这个接口，所以「存 Postgres」和「测试用内存」可以互换。
    """

    async def save_sections(
        self,
        *,
        job_id: str,
        company: str,
        sections: Iterable[dict[str, Any]],
        excerpts: dict[str, str] | None = None,
        as_of: datetime | None = None,
    ) -> int: ...

    async def find_sections(
        self,
        *,
        company_key: str,
        sections: Iterable[str],
        within_days: int = DEFAULT_HISTORY_DAYS,
        as_of: datetime | None = None,
    ) -> dict[str, dict[str, Any]]: ...


class MemoryHistoryStore:
    """进程内历史（无 Postgres 时的兜底；重启即丢，如实说明）。"""

    def __init__(self) -> None:
        self._records: list[dict[str, Any]] = []

    async def save_sections(
        self,
        *,
        job_id: str,
        company: str,
        sections: Iterable[dict[str, Any]],
        excerpts: dict[str, str] | None = None,
        as_of: datetime | None = None,
    ) -> int:
        excerpts = excerpts or {}
        written = 0
        for section in sections:
            key = str(section.get("key") or section.get("section") or "")
            if not key:
                continue
            payload = build_snapshot(section, excerpts.get(key, ""))
            self._records.append(
                {
                    "job_id": job_id,
                    "company": company,
                    "company_key": normalize_company_key(company),
                    "section": key,
                    "as_of": as_of or datetime.now(timezone.utc),
                    "payload": payload,
                }
            )
            written += 1
        return written

    async def find_sections(
        self,
        *,
        company_key: str,
        sections: Iterable[str],
        within_days: int = DEFAULT_HISTORY_DAYS,
        as_of: datetime | None = None,
    ) -> dict[str, dict[str, Any]]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, within_days))
        wanted = [s for s in sections]
        best: dict[str, dict[str, Any]] = {}
        for record in self._records:
            if record["company_key"] != company_key:
                continue
            if record["section"] not in wanted:
                continue
            if record["as_of"] < cutoff:
                continue
            if as_of is not None and record["as_of"] > as_of:
                continue
            current = best.get(record["section"])
            if current is None or record["as_of"] > current["as_of"]:
                best[record["section"]] = record
        return {key: _public_record(rec) for key, rec in best.items()}


class PostgresHistoryStore:
    """Postgres 版历史存储（复用任务台账的连接池，不另开池子）。"""

    def __init__(self, pool: Any) -> None:
        self.pool = pool

    async def setup_schema(self) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(HISTORY_SCHEMA_SQL)

    async def save_sections(
        self,
        *,
        job_id: str,
        company: str,
        sections: Iterable[dict[str, Any]],
        excerpts: dict[str, str] | None = None,
        as_of: datetime | None = None,
    ) -> int:
        excerpts = excerpts or {}
        rows: list[tuple[Any, ...]] = []
        for section in sections:
            key = str(section.get("key") or section.get("section") or "")
            if not key:
                continue
            payload = build_snapshot(section, excerpts.get(key, ""))
            rows.append(
                (
                    job_id,
                    company,
                    normalize_company_key(company),
                    key,
                    json.dumps(payload, ensure_ascii=False),
                    as_of,
                )
            )
        if not rows:
            return 0

        async def op() -> int:
            async with self.pool.connection() as conn:
                cur = conn.cursor()
                await cur.executemany(
                    f"insert into {HISTORY_TABLE}"
                    f" (job_id, company, company_key, section, payload, as_of)"
                    f" values (%s, %s, %s, %s, %s, coalesce(%s, now()))"
                    f" on conflict (job_id, section) do update set"
                    f" company = excluded.company, company_key = excluded.company_key,"
                    f" payload = excluded.payload, as_of = excluded.as_of",
                    rows,
                )
            return len(rows)

        try:
            return await _retry_once(op)
        except Exception as exc:  # noqa: BLE001 —— 历史写失败不该影响主流程
            logger.warning("历史快照写入失败（主流程继续）：%s", exc)
            return 0

    async def find_sections(
        self,
        *,
        company_key: str,
        sections: Iterable[str],
        within_days: int = DEFAULT_HISTORY_DAYS,
        as_of: datetime | None = None,
    ) -> dict[str, dict[str, Any]]:
        wanted = [s for s in sections if s]
        if not wanted:
            return {}

        async def op() -> dict[str, dict[str, Any]]:
            upper_clause = " and as_of <= %s" if as_of is not None else ""
            params: list[Any] = [company_key, wanted, max(1, int(within_days))]
            if as_of is not None:
                params.append(as_of)
            async with self.pool.connection() as conn:
                cur = await conn.execute(
                    f"select distinct on (section) job_id, company, section, as_of, payload"
                    f" from {HISTORY_TABLE}"
                    f" where company_key = %s and section = any(%s)"
                    f"   and as_of >= now() - make_interval(days => %s){upper_clause}"
                    f" order by section, as_of desc",
                    tuple(params),
                )
                rows = await cur.fetchall()
            out: dict[str, dict[str, Any]] = {}
            for row in rows:
                payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"] or "{}")
                out[str(row["section"])] = {
                    "section": str(row["section"]),
                    "job_id": str(row["job_id"]),
                    "company": str(row["company"]),
                    "as_of": _iso(row["as_of"]),
                    "payload": payload,
                }
            return out

        try:
            return await _retry_once(op)
        except Exception as exc:  # noqa: BLE001 —— 查不到就当没有历史
            logger.warning("历史快照查询失败（按没有历史处理）：%s", exc)
            return {}


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _public_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "section": record["section"],
        "job_id": record["job_id"],
        "company": record["company"],
        "as_of": _iso(record["as_of"]),
        "payload": record["payload"],
    }


def history_db_path(base: str | Path = "data") -> Path:
    """给内存实现留个落盘位置的占位：现在不落盘（重启即丢），但路径先定下来。"""
    return Path(base) / "history.json"
