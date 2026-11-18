/**
 * 报告 Markdown 的展示前处理。
 *
 * 后端报告的 References 是「一条一行、行间无空行」的纯文本格式
 * （`[1] 标题 — url`），因为 `evals/metrics.py`、`evals/live_quality.py`
 * 都按行解析来源清单，格式是被评测消费的契约，不能为了好看改成列表。
 *
 * 但 CommonMark 会把段落内的单个换行当作空格，于是 Sources 整段被合并成
 * 一行 URL（对话界面实测）。这里只在**显示前**给来源行之间补一个空行，
 * 让每条独立成段；正文不受影响（正文条目自带 `- ` 列表符号）。
 */
const REFERENCE_LINE = /\n(?=\[\d+\]\s)/g;

export const formatReportMarkdown = (markdown: string): string =>
  markdown.replace(REFERENCE_LINE, '\n\n');
