"""历史对照节点：把「上次结论」挂到本次报告旁边（不作为证据）。

为什么是**确定性调用**而不是让模型自己决定（用户 2026-11-18 拍板）：

- 行为可测、可重复：命中就查，不命中就不查，不依赖模型「想不想」；
- 不花额外模型调用（历史就是一次本地查询，做成工具再让模型选，纯属多一道不确定性）；
- 四个分栏工具仍然是工具形态（`history_company` / `history_industry` /
  `history_financial` / `history_news`），将来图内追问要交给模型决定时，
  直接把同一组工具注入即可，不用改存储层。

边界（很重要）：

- 历史结论是**二手**的：它是上次抽取的结果，不是本次检索到的文档。
  所以它不进 facts、不进 References、不占 `[n]` 编号，只以引用块出现。
- 没开 `history_enabled` 时本节点是彻底的空操作——保证既有路径
  （表单、CLI、评测基线）逐字不变。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from config.loader import Settings
from graph.agents.history_tools import make_history_tools, summarize_history_hit
from persistence.history_store import DEFAULT_HISTORY_DAYS, HistoryStore

logger = logging.getLogger(__name__)


def make_history_node(
    settings: Settings,
    *,
    store: HistoryStore | None,
    within_days: int = DEFAULT_HISTORY_DAYS,
) -> Any:
    """构造历史对照节点（`store` 为 None 时恒为空操作）。"""

    async def history(state: dict[str, Any]) -> dict[str, Any]:
        if store is None or not state.get("history_enabled"):
            return {}
        company = str(state.get("company") or "").strip()
        requested = [
            s for s in (state.get("requested_sections") or [])
            if s in settings.graph.sections
        ]
        if not company or not requested:
            return {}

        tools = make_history_tools(
            store, company=company, sections=requested, within_days=within_days
        )
        context: dict[str, dict[str, Any]] = {}
        for section in requested:
            tool = tools.get(f"history_{section}")
            if tool is None:
                continue
            try:
                raw = await tool.ainvoke({})
                data = json.loads(raw)
            except Exception as exc:  # noqa: BLE001 —— 历史失败不该影响本次报告
                logger.warning("历史查询失败（跳过对照块）：%s", exc)
                continue
            if not data.get("found"):
                continue
            context[section] = summarize_history_hit(data)

        if not context:
            return {
                "review_notes": [
                    {"node": "history", "status": "no_hit", "sections": requested}
                ]
            }
        return {
            "history_context": context,
            "review_notes": [
                {
                    "node": "history",
                    "status": "ok",
                    "sections": sorted(context),
                    "as_of": {
                        key: value.get("as_of") for key, value in context.items()
                    },
                }
            ],
        }

    return history
