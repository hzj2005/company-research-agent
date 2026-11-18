"""R8-P6：金额单位校正（真实 live 报告实测的 10 倍误差）。

背景：抽取要求 claim 用简体中文，模型翻译 `$330 billion` 时只翻数字、漏了量级，
报告里印出「330 亿美元」。提示词加了换算规则后仍有漏网（同一次运行里
`$550 billion` 写成「550 亿」），所以补一层纯规则的确定性校正：

- 数字相同、量级差整十/百/千倍、原文只有一个候选 → 按原文改正；
- 改不了 → 该事实不进报告（宁可少一条，也不印错的钱）。

全部用假 source_texts，0 次外部调用。
"""

from __future__ import annotations

from capabilities.finance_postprocess import fix_amount_unit
from graph.agents.financial.nodes import make_verify_amount_node

SOURCE = "https://e.org/valuation"


def _fact(claim: str, url: str = SOURCE) -> dict[str, object]:
    return {"claim": claim, "source_url": url, "confidence": 0.9}


# ----------------------------------------------------------- 校正规则 ---

def test_unit_slip_is_corrected_from_source() -> None:
    claim = "字节跳动在一次股权出售交易中估值升至 550 亿美元"
    fixed = fix_amount_unit(claim, "ByteDance valuation surges to $550 billion in stake sale")
    assert fixed == "字节跳动在一次股权出售交易中估值升至 5500 亿美元"


def test_correct_amount_is_left_alone() -> None:
    """已经换算对了就别动。"""
    claim = "第二季度营收达约 480 亿美元"
    assert fix_amount_unit(claim, "revenue reached about $48 billion") is None


def test_ambiguous_candidates_are_not_guessed() -> None:
    """原文同时出现 10 亿和 100 亿，没法判断该改哪一个 → 不改。"""
    claim = "估值 100 亿美元"
    assert fix_amount_unit(claim, "valued at $10 billion and at $100 billion") is None


def test_unrelated_number_is_not_corrected() -> None:
    """原文里没有同一个数字 → 不是单位问题，交给节点剔除。"""
    claim = "估值 550 亿美元"
    assert fix_amount_unit(claim, "the company said nothing about money") is None


# ----------------------------------------------------------- 节点行为 ---

def _run(facts: list[dict[str, object]], source_texts: dict[str, str]) -> dict:
    node = make_verify_amount_node("financial")
    return node({"facts": facts, "source_texts": source_texts, "notes": []})


def test_node_corrects_slip_and_keeps_fact() -> None:
    out = _run(
        [_fact("估值升至 550 亿美元")],
        {SOURCE: "ByteDance valuation surges to $550 billion in stake sale"},
    )
    assert out["facts"][0]["claim"].endswith("5500 亿美元")
    assert out["analysis_extra"]["unit_corrected"][0]["from"] == "550 亿美元"
    assert out["notes"][-1]["corrected"] == 1


def test_node_drops_fact_whose_amount_is_nowhere_in_source() -> None:
    """金额既对不上、也不是单位问题 → 不进报告。"""
    out = _run(
        [_fact("估值升至 9900 亿美元"), _fact("2025 年第三季度营收同比增长 25%")],
        {SOURCE: "ByteDance valuation surges to $550 billion"},
    )
    claims = [f["claim"] for f in out["facts"]]
    assert claims == ["2025 年第三季度营收同比增长 25%"], "只有查不到出处的金额被剔除"
    assert out["analysis_extra"]["dropped_amounts"][0]["amount"] == "9900 亿美元"


def test_node_degrades_when_every_fact_is_dropped() -> None:
    out = _run([_fact("估值 42 亿美元")], {SOURCE: "no numbers here"})
    assert out["facts"] == []
    assert out["status"] == "degraded", "剔光了就得按证据不足处理，不能留个空栏目冒充 ok"
    assert "金额" in out["degrade_reason"]


def test_node_keeps_facts_without_amount_or_without_source() -> None:
    """没有金额不用核，没有原文核不了——都不算错，不能删。"""
    out = _run(
        [_fact("公司于 2012 年成立"), _fact("员工数约 15 万人", "https://e.org/other")],
        {SOURCE: "irrelevant"},
    )
    assert len(out["facts"]) == 2
    assert out["analysis_extra"]["dropped_amounts"] == []


# ----------------------------------------------------------- 接线 ---

def test_amount_guard_is_wired_into_financial_and_industry() -> None:
    """两个栏目都会写金额（估值/营收/市场规模），核对节点必须都在。

    2026-11-18 复查发现：只有财务接了核对，行业的市场规模金额（`$574.8 billion`
    这类）一直是裸奔的，同一个 10 倍错误没人挡。
    """
    from capabilities.retrieval import make_document_tool
    from config.loader import get_settings
    from graph.agents.factory import build_all_agent_subgraphs

    settings = get_settings()
    agents = build_all_agent_subgraphs(settings, make_document_tool(settings))
    for section in ("financial", "industry"):
        nodes = {n for n in agents[section].get_graph().nodes if not n.startswith("__")}
        assert "verify_amount" in nodes, f"{section} 子图没有接金额核对"


def test_industry_runs_amount_guard_before_matrix() -> None:
    """顺序必须是 verify_amount → matrix：矩阵拿的是核对过的事实。"""
    from capabilities.retrieval import make_document_tool
    from config.loader import get_settings
    from graph.agents.factory import build_all_agent_subgraphs

    settings = get_settings()
    agents = build_all_agent_subgraphs(settings, make_document_tool(settings))
    edges = {(e.source, e.target) for e in agents["industry"].get_graph().edges}
    assert ("verify_amount", "matrix") in edges
    assert ("extract2", "verify_amount") in edges
