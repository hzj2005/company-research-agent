"""历史快照的**真库**集成测试（Postgres）。

为什么要单独一份：内存版只能证明逻辑对，证明不了 SQL 对。
这个文件在 Postgres 不可用时整体跳过，不让 CI 因环境缺库而红。

    docker compose -f docker-compose.postgres.yml up -d
    uv run python -m persistence.setup_postgres
    uv run pytest tests/test_r9_history_postgres.py -q
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from config.loader import get_settings, resolve_postgres_dsn
from persistence.history_store import (
    PostgresHistoryStore,
    normalize_company_key,
    slice_report_sections,
)


def _dsn_or_skip() -> str:
    try:
        dsn = resolve_postgres_dsn(get_settings())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"没有可用的 Postgres DSN：{exc}")
    if not dsn:
        pytest.skip("没有配置 POSTGRES_DSN")
    return dsn


@pytest.fixture()
def store() -> Any:
    from persistence.job_store import PostgresJobStore

    dsn = _dsn_or_skip()

    async def _make() -> PostgresHistoryStore:
        job_store = await PostgresJobStore(dsn).open()
        history = PostgresHistoryStore(job_store.pool)
        await history.setup_schema()
        history._job_store = job_store  # 供 fixture 收尾
        return history

    try:
        yield asyncio.run(_make())
    except Exception as exc:  # noqa: BLE001
        # 配了 DSN 但 Docker/Postgres 没起来（如 Docker Desktop 关闭）→ 跳过，
        # 而不是让整个测试文件报 ERROR。环境缺失不是代码问题。
        pytest.skip(f"Postgres 不可用（Docker 可能没启动）：{type(exc).__name__}: {exc}")
    finally:
        job_store = getattr(store, "_job_store", None)
        if job_store is not None:
            asyncio.run(job_store.close())


def test_postgres_roundtrip(store: PostgresHistoryStore) -> None:
    """写进去 → 查得到 → as_of 用写入时给的时间。"""
    from datetime import datetime, timezone

    company = "集成测试公司甲"
    as_of = datetime.now(timezone.utc)
    sections = [
        {
            "key": "financial",
            "status": "ok",
            "facts": [
                {"claim": "集成测试：估值 100 亿美元", "source_url": "https://e.org/x", "confidence": 0.8}
            ],
            "conflicts": [],
        }
    ]

    async def _run() -> tuple[int, dict[str, Any]]:
        written = await store.save_sections(
            job_id="itest-1",
            company=company,
            sections=sections,
            excerpts={"financial": "## 财务概况\n\n- 集成测试：估值 100 亿美元\n"},
            as_of=as_of,
        )
        hits = await store.find_sections(
            company_key=normalize_company_key(company), sections=["financial"]
        )
        return written, hits

    written, hits = asyncio.run(_run())
    assert written == 1
    assert "financial" in hits
    payload = hits["financial"]["payload"]
    assert payload["facts"][0]["claim"].startswith("集成测试")
    assert hits["financial"]["as_of"][:10] == as_of.strftime("%Y-%m-%d")

    # 清理：测试数据不留库
    async def _cleanup() -> None:
        async with store.pool.connection() as conn:
            await conn.execute("delete from section_snapshots where job_id = %s", ("itest-1",))

    asyncio.run(_cleanup())


def test_postgres_respects_section_filter(store: PostgresHistoryStore) -> None:
    company = "集成测试公司乙"

    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        await store.save_sections(
            job_id="itest-2",
            company=company,
            sections=[{"key": "news", "status": "ok", "facts": [], "conflicts": []}],
        )
        news = await store.find_sections(
            company_key=normalize_company_key(company), sections=["news"]
        )
        other = await store.find_sections(
            company_key=normalize_company_key(company), sections=["financial"]
        )
        return news, other

    news, other = asyncio.run(_run())
    assert "news" in news
    assert other == {}, "查别的栏目不该返回东西"

    async def _cleanup() -> None:
        async with store.pool.connection() as conn:
            await conn.execute("delete from section_snapshots where job_id = %s", ("itest-2",))

    asyncio.run(_cleanup())


def test_slicing_helper_matches_real_report_shape() -> None:
    report = (
        "# X 研究报告\n\n## 公司概况\n\n- A。 [1]\n\n## 财务概况\n\n- B。 [2]\n\n"
        "## References\n\n[1] t1 — https://e.org/1\n[2] t2 — https://e.org/2\n"
    )
    out = slice_report_sections(report, {"company": "公司概况", "financial": "财务概况"})
    assert set(out) == {"company", "financial"}
    assert "References" not in out["company"]
