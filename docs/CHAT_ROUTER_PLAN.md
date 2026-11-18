# 对话式意图路由（R8）规划

> 状态：**P1–P5 已实施（2026-11-18），P6 live 验证待做**。决策日期 2026-11-18。

## 1. 目标

用户用自然语言说一句话（如「帮我看看 Notion 最近的融资和新闻」），系统：

1. 判断**公司主体**；
2. 判断**想看四个栏目中的哪几个**（1–4 个）；
3. 通过 LangGraph Orchestrator **只派发被选中的子图**；
4. 报告**只渲染选中栏目**（未选栏目不出现，也不写拒答话术）；
5. 用对话方式回复，并明确告知本次调研范围。

## 2. 已定决策（用户确认）

| 决策 | 结论 | 影响 |
|---|---|---|
| 对话轮次 | **支持多轮** | 会话状态（thread_id → company / last_sections）放 **API 层**，图只负责单轮路由 |
| 意图不明时 | **先追问范围**，不默认全跑 | 路由需要 `clarify(scope)` 分支；追问必须给可点选项 |
| 前端形态 | **对话做首页，原表单保留**为「完整报告」入口 | 新增 ChatPanel，不删 ResearchForm |
| 交互风格 | **多交流**：不确定就问，不猜 | 澄清优先于默认值；范围在报告顶部显式标注 |

## 3. 架构位置

```
用户消息 → route(新节点) → research(orchestrator) → briefing → 回复
                │                 │                      │
                └─ clarify ───────┘                      └─ 只渲染 requested_sections
```

- 路由是**图内节点**，不是 API 层判断——这样可被单测与评测覆盖；
- 会话状态在 API 层，图保持无状态（除 checkpoint）；
- 复用现有 `Send` 派发机制：`dispatch_edge` 已经按 state 里的白名单发 `Send`，不需要改机制，只需给出正确名单。

## 4. 路由规格

### 4.1 输出（结构化）

```json
{
  "company": "Notion",
  "sections": ["financial", "news"],
  "need_clarify": false,
  "clarify_kind": null,
  "question": null,
  "reason": "用户点名融资与新闻"
}
```

`clarify_kind`：`company`（缺主体）/ `scope`（有主体但没范围）/ `followup`（指代不明）。

### 4.2 判定规则

- 栏目映射：公司概况=公司是什么/做什么/成立/总部/规模；行业概况=行业/市场/竞品/份额；财务概况=营收/融资/估值/财报；新闻动态=最近动态/发布/合作/收购。
- 允许多选；`"全部/全面/完整调研"` → 四栏。
- **否定排除**：`"不要新闻"` → 其余三栏。
- 只给公司、没给范围 → `clarify(scope)`（用户决策：不默认全跑）。
- 没给公司 → `clarify(company)`。
- 多轮指代（`"那财务呢"`）→ 由 API 层把上轮 company 注入，路由只需判 sections。

### 4.3 兜底（无 key / fixture / LLM 失败）

- 关键词规则：财务/融资/营收/估值 → financial；竞品/行业/市场 → industry；新闻/动态/发布 → news；公司/介绍/成立 → company。
- 规则判不出范围 → `clarify(scope)`，**不猜全跑**。
- 规则判不出公司 → `clarify(company)`。
- 非法输出（空集、未知栏目名）→ 丢弃非法值后按兜底处理，并留痕 `route` note。

## 5. 运行时契约

### 5.1 `POST /chat`

请求：`{"message": "...", "thread_id": "可选"}`

**追问**：

```json
{"type": "clarify", "thread_id": "t-1", "company": "Notion",
 "clarify_kind": "scope",
 "question": "你想看 Notion 的哪几块？",
 "options": [{"key":"company","label":"公司概况"},{"key":"industry","label":"行业竞争"},
             {"key":"financial","label":"财务融资"},{"key":"news","label":"新闻动态"},
             {"key":"all","label":"全都要"}]}
```

**受理**：

```json
{"type": "accepted", "thread_id": "t-1", "job_id": "...", "company": "Notion",
 "sections": ["financial","news"], "route": {"source":"llm","reason":"..."}}
```

### 5.2 进度

复用 `GET /research/{job_id}/stream`，新增首个事件：

```json
{"type":"route","company":"Notion","sections":["financial","news"]}
```

### 5.3 会话

`thread_id → {company, last_sections, turns[]}`；追问后用户回「财务和新闻」时，用上轮 company 合并再发起。会话存储先走内存，`JOB_STORE=postgres` 时落库。

## 6. 改动清单

| 文件 | 改动 |
|---|---|
| `graph/nodes/router.py`（新） | LLM 结构化路由 + 规则兜底 + 输出校验 |
| `graph/state.py` | 新增 `requested_sections`、`route_meta`、`clarify` |
| `graph/builder.py` | `grounding → route → research → briefing` |
| `graph/orchestrator.py` | `pending_sections` 改读 `requested_sections`；`arbitrate` 只统计选中栏目 |
| `graph/nodes/report.py` | 第 195 行起只遍历 `requested_sections`（不再把「未派发」当「拒答」） |
| `graph/nodes/human_review.py` | 复核预览只列选中栏目 |
| `application.py` | 新增 `POST /chat`、会话表；SSE 增加 `route` 事件 |
| `ui/src/components/ChatPanel.tsx`（新） | 消息列表、范围 chips、补全入口 |
| `ui/src/App.tsx` | 首页切对话，保留「完整报告」入口 |
| `tests/` | 路由单测、子集报告契约、拓扑/轨迹断言更新 |
| `evals/` | 新增 routing accuracy 与 6–8 条子集 case |

## 7. 阶段与验收

| 阶段 | 验收标准 |
|---|---|
| P1 路由节点 | 20 条中文 utterance 单测；LLM 路径注入式、规则路径全 0 调用；非法输出被纠正并留痕 |
| P2 子集派发与报告 | 只选财务+新闻：报告仅两段、References 只含这两段 URL、其余栏目零出现（不是拒答话术） |
| P3 `/chat` + 会话 | 「帮我查 Notion 财务」→ accepted `[financial]`；「帮我查一下」→ clarify(scope)；「那新闻呢」→ 继承 company |
| P4 前端对话 | 一句话出报告；范围 chips 可见；「补全其余栏目」可一键重跑 |
| P5 评测 | 旧 case 默认全选、基线不漂移；新增 routing case 有期望集合比对 |
| P6 live | 2 条真跑：全量 1 条 + 只财务 1 条，量化后者省下的检索次数 |

## 8. 风险

1. **路由少判栏目** → 报告静默变短。缓解：报告顶部标注范围 + 「补全其余栏目」入口。
2. **多轮指代**：图内不做指代消解，交给 API 层注入 company；指代仍不明 → `clarify(followup)`。
3. **评测被动**：新增 `route` 节点会改 `node_trace`，「四段齐全」类断言需区分 requested/降级。
4. **fixture 抖动**：规则兜底必须确定性；LLM 路径只能用注入式测试。
5. **成本**：每轮 +1 次路由 LLM 调用（约 200 tokens）；只选 1 栏反而省检索。

## 9. 不做的事

- 不把整张图改成聊天机器人（state 里塞 messages 语义会与 HITL interrupt 冲突）；
- 不在聊天里做人工复核（保留旧端点的 HITL）；
- 不为了「看起来智能」让 LLM 自由发挥栏目名——只允许四个固定 key。

## 10. 实施记录

### P1 意图路由节点（已完成 2026-11-18）

- `graph/nodes/router.py`：`RouteDecision`（与 LLM 结构化输出共用）+ 规则兜底 + 校验。
- 主图变 6 节点：`grounding → route → research → briefing`；**route 只写 state，不改派发**，
  这样 P1 不会把评测基线一起带偏（gate 仍全 1.0）。
- 新增 state 字段：`user_message` / `requested_sections` / `route_meta` / `clarify`；
  `requested_sections` 与旧 `sections_to_research`（重试白名单）刻意分开。
- 规则覆盖：单选/多选/「不要新闻」排除/「全部」/只给公司→追问范围/指代→追问公司；
  中文公司名覆盖「只看X的财报」「X最近…」，并对「什么/那家/我们」等做停用词拦截。
- 验证：新增 16 个测试（LLM 路径注入，0 真实调用）；**612 passed**；评测 gate PASS。
- 真实 DashScope 抽检 3 条（无检索、仅小模型调用），判定与规则一致；
  抽检发现并修掉「LLM 返回 company=null」的缺口（节点用启发式补公司名，追问话术带主体）。

### P2 子集派发 + 报告契约（已完成 2026-11-18）

- `ResearchSubgraphInput/State` 补 `requested_sections`——不补的话编排子图会在入口
  把字段过滤掉，**报告只渲染一段、四个 Agent 却全跑了**（实测踩到，白花检索与 LLM）。
- `pending_sections` = requested ∩ 重试白名单；`selected_sections` 在「要追问」时返回空。
- `arbitrate` / `human_review` 只看选中的栏目。
- 主图加条件边：`route -(clarify)-> briefing`，追问时**一个子图都不跑**。
- `report`：只渲染 requested；**未请求 ≠ 证据不足**，不再补拒答话术；追问分支输出话术。

### P3 `/chat` 接口（已完成 2026-11-18）

- `POST /chat {message, thread_id?}` → `clarify`（不建任务）或 `accepted`（job_id + sections + stream）。
- 会话：`thread_id → {company, last_sections}`，支持「那新闻呢」继承上一家。
- `/chat` 判定后把 `route_locked=True` 传给图，**不再重复调一次模型**（`route_meta.source=locked`）。
- 抽出共用 `_enqueue_job`，`/research` 与 `/chat` 走同一套登记逻辑。

### P4 对话界面（已完成 2026-11-18）

- 新增 `ChatPanel`：消息列表、追问选项可点、SSE 进度、报告作为一条消息渲染、
  「补全其余栏目」一键补跑。
- `App` 默认对话视图；原表单/历史/HITL 完整保留在「完整报告」页签。
- `npm run build` 通过（tsc + vite）。

### P5 路由评测（已完成 2026-11-18）

- `evals/routing_eval.py` + `routing_cases.json`：16 条 utterance，标准答案含
  公司 / 栏目集合 / 是否追问；规则路径 0 成本，`--live` 加真实模型对照。
- 过程中修掉三个真问题：`查查` 吞掉公司名；「融资、竞品、新闻都要」被当成四栏全要；
  多轮「那新闻呢」模型回空栏目集合（提示词明确 known_company + 加关键词兜底）。
- 评测器自身也有 bug：live 模式下「规则块」也走了 LLM（两行数字一样即证据），已加 `force_rules`。
- 结果：**规则 16/16、真实 LLM 16/16**，留档 `evals/routing_eval.json`。

### P6 换公司与追问主体修复（已完成 2026-11-18）

界面实测截图暴露两个真 bug，都出在「公司主体」上：

1. **换公司没生效**：会话查过 Notion，用户接着说「字节跳动的公司概况」，
   报告还是 Notion 的。根因是节点里 `company_hint or decision.company` 让
   **会话继承的上一家先声夺人**，本句点名的公司被压掉；`rule_route` 同样的顺序。
   修法：优先级改成「本句点名的公司 > 模型在本句读到的公司 > 会话继承 > 模型兜底」，
   并只在本句出现过才采信模型给的公司（防它回显旧公司）。
2. **追问话术拿旧公司顶包**：「字节跳动」四个字发出去，回的是「想看 Notion 的哪几块？」。
   根因同上，外加 `guess_company` 不认「整句只有一个名字」这种最常见的一步。
   修法：新增 `named_company` / `_bare_company`（剥客套与动词后只剩一个名字即认定为公司），
   加 `_NOISE_SUBSTRINGS` 子串拦截（「最近新闻」「财务情况」不再被当成公司名），
   并对吞进需求词的 token 从尾部截断（「苹果现在什么情况」→「苹果」）。

连带修掉两个次要问题：

- 模型给出 `clarify_kind=scope` 却没有公司 → 自相矛盾（问哪几块之前得先知道问谁），
  强制降级成 `company` 追问；live 评测里「我们最近要看什么」就是这条。
- 对话界面 References 糊成一行：报告是「一条一行、行间无空行」的契约格式
  （`evals/metrics.py` / `evals/live_quality.py` 按行解析），Markdown 会把单换行合并。
  **没有改报告格式**（那会连带改评测解析与已发布的数字），改在 UI 侧
  `formatReportMarkdown` 给来源行补空行。

验证：

- 新增 8 个测试（规则换公司 / 裸名字 / 指代继承 / 噪声词 / LLM 换公司回写 /
  scope 无公司降级 / `/chat` 中途换公司 / 追问话术不带旧公司）；**638 passed**。
- 路由评测扩到 19 条（+3 条换公司用例）：规则 19/19、真实 LLM 19/19。
- 真实模型抽检 4 条（3 条换公司 + 1 条矛盾追问，0 次检索）：判定与预期一致。

> 顺带发现的漂移（不是本次改动引入）：fixture 标准答案已在 R7 扩到 31 条，
> 但 `evals/scorecard.json` 与 `docs/RESUME_EVIDENCE.md`（F29=23）、
> `docs/LIVE_REPORT.md` 还停在旧的 23 条基线上。已重新跑评测并重生成两份文档，
> F29 改为 31，A/B 表里的 `fact_accuracy`（0.869565→0.903226）与 p95 墙钟同步更新。

#### 顺带：真实报告里的金额量级错误（同一次实机验证发现）

切到真实模式跑字节跳动，财务栏印出「估值超过 330 亿美元」——原文是 `$330 billion`，
差 10 倍；同一次运行里 `$48 billion → 480 亿` 又是对的，说明是模型翻译时漏了量级换算。

- 根因两处：抽取提示词要求 claim 全中文，又只说「数字原样保留」，没给人均换算口径；
  财务 addendum 更直接写着「不要换算」，与中文输出自相矛盾。
- 治不了的部分：提示词加了口径后，同一次修复里 `$550 billion → 550 亿` 仍漏，
  **算术不能指望模型**。
- 所以补了确定性校正 `capabilities/finance_postprocess.py: fix_amount_unit`：
  数字相同、量级差整十/百/千倍、原文唯一候选 → 按原文改正；多候选不动（不猜）。
- `verify_amount` 节点从「只记录」改成「会动作」：能校正的改正并留痕，
  核对不上的事实不进报告（`dropped_amounts`），全剔光则置 degraded。
- 复跑结果（Tavily 命中缓存，0 credits）：3300 / 480 / 430 / 500 / 4800 / 5500 亿美元全部正确。
- **补上了行业侧**：`verify_amount` 原本只在 financial 子图，行业竞争里的市场规模
  金额（`$574.8 billion` 这类）只有提示词约束。现已把节点提到
  `graph/agents/amount_guard.py` 共用，并接在 `extract2 → verify_amount → matrix`
  之前——两轮抽到的 facts 一起核，矩阵只拿核对过的事实。

#### 竞品第二阶段：从「花钱不办事」到能用（同一次实机复查继续）

用户选择「修模板 + 渲染矩阵」，实测三轮（第 2、3 轮全部命中缓存，只第 2 轮花了 6 credits）：

| 问题 | 修法 |
|---|---|
| 查询写死 SaaS 口径 `pricing features positioning`，平台型公司抓回一堆云服务价目表 | 按栏目事实判断 profile：平台型查 `market share revenue users competition`，订阅型才查 pricing/features |
| 候选名切坏（`阿里巴巴等本`、`还包括腾讯`、`电商`、`AI`） | 先按分隔符切、剥开头连接词、在「等」处截断；类目词（电商/内容/游戏/AI…）进黑名单 |
| 矩阵默认不渲染（postprocess 默认关），钱花了报告里看不到 | 默认改 true；矩阵按维度渲染引用块，每格带 `[n]` |
| 同一句话填满一行（「字节跳动的对手是腾讯、百度」） | 选句优先「只提到这一个主体」的句子；渲染时同一句话只留一格，去重后不足两格就不画 |
| 正文混进整段维基原文（带 `[edit]`、表格、几百字英文） | `capabilities/structured.py: sanitize_facts` 在抽取出口挡掉多行/表格标记/超长/无中文大段，三条降级路径都接 |

**仍存的局限**（如实记）：

- 矩阵是「同一维度、各主体各一句原文」，不是结论；对「竞品名单型」事实价值有限，
  真正有信息量的是市场规模/增速这类维度。
- 竞品候选仍靠词表+句式，可能抽到目标公司自己的产品（今日头条/西瓜视频），
  第二轮等于搜了自己；这次只是被 query 口径救了回来。

### P8 历史快照 + 分栏历史工具（已完成 2026-11-18）

用户需求：「记录历史查询数据；用户查询时先问要不要展示历史；要的话展示上一次的历史」。
用户方案：四个业务的历史查询各封装成一个工具。用户拍板：**四工具 + Postgres 存储 +
只展示上次结论 + 同公司同栏目 30 天内才问 + 工具由确定性节点调用 + 历史只做对照参考**。

实现：

- **存储**：`persistence/history_store.py`（`section_snapshots` 表：job_id / company /
  company_key / section / as_of / payload）。`company_key` 做公司名归一化
  （字节跳动 = 字节跳动有限公司 = ByteDance Inc.），否则「明明查过却说没有历史」。
  另有内存实现（无 Postgres 时的兜底，重启即丢，如实说明）。
- **回填**：新表上线时老的 29 份报告只有整篇文本，用
  `persistence/backfill_history.py` 按 `## 标题` 切段回填 60 条快照；
  `as_of` 用**那次调研的时间**（不是回填时间），`[n]` 编号换回当时的 URL。
- **四个工具**：`graph/agents/history_tools.py` 的 `history_company` / `history_industry` /
  `history_financial` / `history_news`。**公司在构造时绑定**（模型不能查别家），
  可传 `as_of` 查更早那次。
- **提问**：`/chat` 路由判定后查快照 → 命中则返回 `history_offer`（**不建任务、不花额度**），
  用户选「看上次结论」→ 直接返回上次结论；选「重新调研」→ 正常跑，并带上历史对照。
- **对照渲染**：主图新增 `history` 节点（research 之后、briefing 之前），
  只有 `history_enabled` 时才动作；历史以 `> 历史对照（as_of …）` 引用块出现，
  **不进 facts、不进 References、不占 `[n]`** → 评测口径零变化。

实测（fixture + Postgres）：`2026-11-16 12:02 查过 Notion 的财务融资，要看上次的结论吗？`
→ 返回 2 条上次结论（含原来源 URL）→ 选「重新调研」→ 报告末尾出现历史对照块，
本次 References 未被历史来源污染。

验证：新增 20 条测试（策略/工具/节点/渲染/接口 + 3 条 Postgres 真库集成）；
**683 passed**；评测 gate PASS、无回归。
