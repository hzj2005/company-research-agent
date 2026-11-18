"""Industry Agent 子图拓扑（九节点，R7 起有唯一的两轮检索，R8 加金额核对）。

    retrieve → guard → extract → judge ─┬─ ok → scan ─┬─ 有名单 → fetch → extract2 ─┐
                      ↑                  └ 不足→retrieve  │                          │
                      │                                 └─ 无名单 ───────────┐       │
                      └──────────────────────────────────────────────┐      ↓       ↓
                                                                   matrix ← verify_amount
                                                                     ↓
                                                                   write → END

为什么必须两阶段：第一轮 query 围绕目标公司（`X industry market landscape
competitors`），拿到的是"提到竞品"的行业文章，不是竞品自己的事实。矩阵要填格子，
就得拿名单再查一轮（`Obsidian pricing features positioning`）。

为什么加 verify_amount（2026-11-18 复查）：行业结论一半是市场规模、增长率这类
金额，实测同一个错误形态——`$574.8 billion` 被写成「574.8 亿美元」（差 10 倍）。
核对接在 matrix 之前，两轮抽到的 facts 一起核。

成本：每条竞品 1 次检索（advanced=2 credits），由 `graph.competitor_fetch`
两个开关约束；关闭后拓扑退回单阶段，行为与 R4 一致。
"""

from __future__ import annotations

from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph

from config.loader import Settings
from graph.agents.amount_guard import make_amount_guard_node
from graph.agents.industry.analyzer import analyze_industry
from graph.agents.industry.nodes import (
    industry_extract,
    make_competitor_fetch_node,
    make_competitor_scan_node,
    route_after_scan,
)
from graph.agents.industry.state import (
    IndustryAgentInput,
    IndustryAgentOutput,
    IndustryAgentState,
)
from graph.agents.primitives import (
    limits_from,
    make_analyzer_node,
    make_extract_node,
    make_guard_node,
    make_judge_node,
    make_retrieve_node,
    make_write_node,
    route_after_judge,
)


def build_industry_subgraph(settings: Settings, document_tool: StructuredTool) -> object:
    section = "industry"
    limits = limits_from(settings)

    builder = StateGraph(
        IndustryAgentState,
        input_schema=IndustryAgentInput,
        output_schema=IndustryAgentOutput,
    )
    builder.add_node("retrieve", make_retrieve_node(section, document_tool))
    builder.add_node("guard", make_guard_node(section, settings, limits, entity_guard=False))
    builder.add_node("extract", make_extract_node(section, industry_extract, settings))
    builder.add_node("judge", make_judge_node(section, limits))
    builder.add_node("scan", make_competitor_scan_node(section, settings))
    builder.add_node("fetch", make_competitor_fetch_node(section, document_tool))
    builder.add_node("extract2", make_extract_node(section, industry_extract, settings))
    builder.add_node("verify_amount", make_amount_guard_node(section))
    builder.add_node("matrix", make_analyzer_node(section, analyze_industry, settings))
    builder.add_node("write", make_write_node(section, settings, limits))

    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "guard")
    builder.add_edge("guard", "extract")
    builder.add_edge("extract", "judge")
    builder.add_conditional_edges(
        "judge", route_after_judge, {"retry": "retrieve", "continue": "scan"}
    )
    builder.add_conditional_edges(
        "scan", route_after_scan, {"fetch": "fetch", "matrix": "verify_amount"}
    )
    builder.add_edge("fetch", "extract2")
    # 两轮抽到的事实一起核：金额写错是数字问题，跟哪一轮检索来的无关
    builder.add_edge("extract2", "verify_amount")
    builder.add_edge("verify_amount", "matrix")
    builder.add_edge("matrix", "write")
    builder.add_edge("write", END)
    return builder.compile()
