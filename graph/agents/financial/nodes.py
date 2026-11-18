"""Financial Agent 的栏目专属实现 + 两个独有节点。

财务是唯一"先确认主体、再谈钱、最后核数字"的栏目：
- `bind_subject`：判定上市状态，避免把同名公司（含上市公司行情页）的钱当成本公司的；
- `verify_amount`：抽取后立刻核对金额是否原样出现在原文，独立留痕。

两个节点都只**记录/标注**，不删数据——`unknown` 不能当 `not_listed` 用。
例外是 `verify_amount`：金额核对不上的事实会被剔除（见该节点的 docstring），
因为报告里印一个错的金额，比少一条事实更糟。
"""

from __future__ import annotations

from typing import Any

from capabilities.finance_postprocess import (
    amount_in_source,
    extract_amount,
    fix_amount_unit,
    verify_amounts,
)
from capabilities.subject_binding import bind_subject
from config.loader import Settings
from graph.agents.extract import extract_with_fallback
from graph.agents.financial.prompts import FINANCIAL_ADDENDUM
from graph.agents.primitives import to_facts


async def financial_extract(
    company: str, section: str, docs: list[dict[str, Any]], settings: Settings
) -> tuple[list[dict[str, Any]], str, list[dict[str, Any]]]:
    """Financial extract：本栏目 prompt + 共享三级降级链。"""
    return await extract_with_fallback(
        company, section, docs, settings, addendum=FINANCIAL_ADDENDUM
    )


def make_bind_subject_node(section: str) -> Any:
    """主体绑定节点：判定上市状态（listed / not_listed / unknown）。"""

    def bind(state: dict[str, Any]) -> dict[str, Any]:
        binding = bind_subject(state["company"], state.get("docs") or []).to_dict()
        return {
            "subject_binding": binding,
            "notes": [
                *(state.get("notes") or []),
                {
                    "node": "bind_subject",
                    "section": section,
                    "status": binding["status"],
                    "ticker": binding["ticker"],
                    "reason": binding["reason"],
                },
            ],
        }

    return bind


def make_verify_amount_node(section: str) -> Any:
    """金额核对节点：纯规则，不做时间线、不判冲突。

    2026-11-18 改动：这里**不再只记录**。真实报告实测 `$330 billion` 被写成
    「330 亿美元」，而原来的实现只是把这条记进 `unverified_amounts`，报告里
    照旧印出错的钱。现在的处理分三档：

    1. 原文支持（字面或跨语言数值等价）→ 保留；
    2. 数字对得上、量级差整十/百/千倍 → 按原文改正（`550 亿` + `$550 billion`
       → `5500 亿美元`），并在 notes 里留痕；
    3. 原文完全对不上 → **不进报告**（记进 `dropped_amounts`），
       宁可少一条事实，也不印一个查不到出处又算错的钱。
    """

    def verify(state: dict[str, Any]) -> dict[str, Any]:
        facts = list(state.get("facts") or [])
        source_texts = state.get("source_texts") or {}

        kept: list[dict[str, Any]] = []
        corrected: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        for raw in facts:
            claim = str(raw.get("claim") or "")
            url = str(raw.get("source_url") or "")
            amount = extract_amount(claim)
            source = source_texts.get(url, "")
            if not amount or not source:
                # 没有金额（不需要核）或没有原文（核不了，不算错）
                kept.append(raw)
                continue
            if amount_in_source(amount, source):
                kept.append(raw)
                continue
            fixed = fix_amount_unit(claim, source)
            fixed_amount = extract_amount(fixed) if fixed else None
            if fixed and fixed_amount and amount_in_source(fixed_amount, source):
                corrected.append(
                    {"from": amount, "to": fixed_amount, "source_url": url, "claim": fixed}
                )
                kept.append({**raw, "claim": fixed})
            else:
                dropped.append({"claim": claim, "amount": amount, "source_url": url})

        check = verify_amounts(to_facts(kept), source_texts=source_texts)
        return {
            "facts": kept,
            "analysis_extra": {
                "amount_verified": len(check["verified"]),
                "unverified_amounts": check["unverified"],
                "unchecked_amounts": len(check["unchecked"]),
                "unit_corrected": corrected,
                "dropped_amounts": dropped,
            },
            "notes": [
                *(state.get("notes") or []),
                {
                    "node": "verify_amount",
                    "section": section,
                    "verified": len(check["verified"]),
                    "unverified": len(check["unverified"]),
                    "unchecked": len(check["unchecked"]),
                    "corrected": len(corrected),
                    "dropped": len(dropped),
                },
            ],
            **({"degraded": True, "degrade_reason": "金额与原文对不上，已剔除相关事实"}
               if dropped and not kept else {}),
        }

    return verify
