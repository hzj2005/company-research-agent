"""金额核对节点（财务、行业竞争共用）。

为什么单独抽一个模块：财务和行业都会写金额（估值、营收、市场规模），
错误形态一模一样——把 `$330 billion` 写成「330 亿美元」，差 10 倍，
读者无法察觉。R7 只在财务接了核对，行业里的市场规模金额一直是裸奔的
（2026-11-18 复查确认），所以提成共用节点，两个栏目都接。

处理分三档（纯规则、0 调用）：

1. 原文支持（字面或跨语言数值等价）→ 保留；
2. 数字对得上、量级差整十/百/千倍 → 按原文改正，并在 notes 留痕；
3. 原文完全对不上 → **不进报告**（记进 `dropped_amounts`）。

宁可少一条事实，也不印一个查不到出处又算错的钱。
"""

from __future__ import annotations

from typing import Any

from capabilities.finance_postprocess import (
    amount_in_source,
    extract_amount,
    fix_amount_unit,
    verify_amounts,
)
from graph.agents.primitives import to_facts


def make_amount_guard_node(section: str) -> Any:
    """按栏目名构造金额核对节点（写入过滤后的 facts）。"""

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
            **(
                # 全被剔光 = 这一栏没有可信事实了，交给下游按「证据不足」处理。
                # 用 status 而不是自造 degraded 字段：status 在子图状态里，
                # 下游 write / 报告拼装都认它。
                {"status": "degraded", "degrade_reason": "金额与原文对不上，已剔除相关事实"}
                if dropped and not kept
                else {}
            ),
        }

    return verify
