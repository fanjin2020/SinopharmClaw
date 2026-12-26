import type { Published, Result, Trial } from "./api";

const STATUS_LABELS: Record<string, string> = {
  pending: "待结账",
  undefined: "不可计算",
  unavailable: "无可披露数据",
  sample: "合成",
  value: "已核验",
  mixed: "混合结果",
  available: "有值",
  empty: "无可用值",
  partial_available: "部分结果可用",
};

function textOr(value: string | null | undefined, fallback: string): string {
  return value === "" ? fallback : (value ?? fallback);
}

function escapeHtml(text: string): string {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function buildWatermarkDataUri(label: string): string {
  const safe = escapeHtml(label);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="380" height="220"><text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" fill="rgba(15,118,110,0.09)" font-family="sans-serif" font-size="14" transform="rotate(-24 190 110)">${safe}</text></svg>`;
  return `url("data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}")`;
}

export function captureChartSvgs(container: HTMLElement | null): string[] {
  if (!container) return [];
  const svgs = Array.from(container.querySelectorAll("figure svg"));
  return svgs
    .map((node) => {
      const clone = node.cloneNode(true) as SVGSVGElement;
      if (!clone.getAttribute("xmlns")) {
        clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
      }
      clone.style.maxWidth = "100%";
      clone.style.height = "auto";
      return clone.outerHTML;
    })
    .filter((html) => html.length > 0);
}

export function buildExecutiveBriefingHtml(options: {
  title: string;
  purpose?: string;
  agentName?: string;
  exporterName: string;
  request?: Trial;
  result: Result;
  chartSvgs?: string[];
  exportedAt?: Date;
}): string {
  const {
    title,
    purpose = "",
    agentName = "",
    exporterName,
    request,
    result,
    chartSvgs = [],
    exportedAt = new Date(),
  } = options;

  const exportedText = exportedAt.toLocaleString("zh-CN", { hour12: false });
  const proofShort = (result.proof || "N/A").slice(0, 12);
  const watermarkText = `国药云智 · ${exporterName} · ${exportedText} · 核验 ${proofShort}`;
  const watermarkBg = buildWatermarkDataUri(watermarkText);

  const periodRange = request
    ? request.end_month
      ? `${request.month} 至 ${request.end_month}`
      : request.month
    : "—";
  const comparisonText = textOr(request?.comparison, "无对比");
  const validCells = result.cells.filter((c) => c.value !== null).length;
  const nonValueCells = result.cells.length - validCells;
  const redlineCount = result.citations.reduce(
    (sum, c) => sum + (c.review?.length ?? 0),
    0,
  );

  const chartsHtml = chartSvgs.length
    ? `<section class="section">
        <h2>一、核心可视化图表</h2>
        <div class="charts">${chartSvgs
          .map((svg) => `<div class="chart-card">${svg}</div>`)
          .join("")}</div>
      </section>`
    : "";

  const citationsHtml = result.citations.length
    ? `<section class="section">
        <h2>制度依据与红线复核提醒</h2>
        <ul class="citations">
          ${result.citations
            .map(
              (c) =>
                `<li><strong>${escapeHtml(c.title)}</strong>${c.page ? `（第 ${c.page} 页）` : ""}${
                  c.clause
                    ? ` · 条款：${escapeHtml(c.clause)} · <span class="badge-warn">待复核证据：${escapeHtml(c.review?.length ? c.review.join("、") : "无触发项")}</span>`
                    : ""
                }</li>`,
            )
            .join("")}
        </ul>
      </section>`
    : "";

  const rowsHtml = result.cells
    .map((c) => {
      const valText =
        c.value === null
          ? (STATUS_LABELS[c.state] ?? c.state)
          : `${c.value} ${c.unit}`;
      return `<tr>
        <td>${escapeHtml(c.id)}</td>
        <td>${escapeHtml(c.period)}</td>
        <td>${escapeHtml(c.label)}</td>
        <td>${escapeHtml(c.group || "授权汇总")}</td>
        <td class="num">${escapeHtml(valText)}</td>
        <td>V${c.version}</td>
      </tr>`;
    })
    .join("");

  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>${escapeHtml(title)} - 国药云智经营分析简报</title>
  <style>
    @page { size: A4; margin: 14mm; }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 28px 32px;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
      color: #0f172a;
      background-color: #ffffff;
      background-image: ${watermarkBg};
      background-repeat: repeat;
      line-height: 1.6;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }
    .header {
      border-bottom: 2px solid #0f766e;
      padding-bottom: 14px;
      margin-bottom: 18px;
    }
    .brand {
      font-size: 12px;
      color: #0f766e;
      font-weight: 600;
      letter-spacing: 0.06em;
    }
    h1 { margin: 6px 0 6px; font-size: 22px; }
    .purpose { margin: 0 0 10px; font-size: 13px; color: #475569; }
    .meta {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      font-size: 12px;
      color: #334155;
    }
    .kpis {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 20px;
    }
    .kpi {
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      padding: 10px 12px;
      background: rgba(248, 250, 252, 0.85);
    }
    .kpi-label { font-size: 11px; color: #64748b; }
    .kpi-val { font-size: 18px; font-weight: 700; margin-top: 2px; }
    .section { margin-bottom: 20px; }
    h2 {
      font-size: 15px;
      margin: 0 0 10px;
      padding-left: 8px;
      border-left: 3px solid #0f766e;
    }
    .charts { display: grid; gap: 14px; }
    .chart-card {
      border: 1px solid #e2e8f0;
      border-radius: 8px;
      padding: 12px;
      background: rgba(255, 255, 255, 0.92);
      page-break-inside: avoid;
    }
    .citations { margin: 0; padding-left: 18px; font-size: 13px; }
    .badge-warn { color: #b45309; font-weight: 600; }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
      background: rgba(255, 255, 255, 0.92);
    }
    th, td { border: 1px solid #cbd5e1; padding: 7px 9px; text-align: left; }
    th { background: #f1f5f9; font-weight: 600; }
    td.num { text-align: right; font-variant-numeric: tabular-nums; }
    .footer {
      margin-top: 24px;
      padding-top: 10px;
      border-top: 1px dashed #cbd5e1;
      font-size: 11px;
      color: #64748b;
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }
  </style>
</head>
<body>
  <header class="header">
    <div class="brand">国药云智 · 授权核验经营分析简报</div>
    <h1>${escapeHtml(title)}</h1>
    ${purpose ? `<p class="purpose">${escapeHtml(purpose)}</p>` : ""}
    <div class="meta">
      ${agentName ? `<span>归属助手：${escapeHtml(agentName)}</span>` : ""}
      <span>统计期间：${escapeHtml(periodRange)}</span>
      <span>对比方式：${escapeHtml(comparisonText)}</span>
      <span>导出人：${escapeHtml(exporterName)}</span>
      <span>导出时间：${escapeHtml(exportedText)}</span>
    </div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="kpi-label">报告状态</div><div class="kpi-val">${escapeHtml(result.status ? (STATUS_LABELS[result.status] ?? result.status) : "已核验")}</div></div>
    <div class="kpi"><div class="kpi-label">已核验有效证据</div><div class="kpi-val">${validCells} 项</div></div>
    <div class="kpi"><div class="kpi-label">待结账 / 受限项</div><div class="kpi-val">${nonValueCells} 项</div></div>
    <div class="kpi"><div class="kpi-label">制度红线待复核</div><div class="kpi-val">${redlineCount} 项</div></div>
  </section>

  ${chartsHtml}
  ${citationsHtml}

  <section class="section">
    <h2>完整核验证据明细表</h2>
    <table>
      <thead>
        <tr><th>证据号</th><th>统计期间</th><th>指标名称</th><th>分析分组</th><th>核验数值</th><th>口径版本</th></tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  </section>

  <footer class="footer">
    <span>防伪核验凭据：${escapeHtml(result.proof || "—")}</span>
    <span>本简报按导出人实时授权范围生成，禁止向未授权人员转发敏感明细</span>
  </footer>
</body>
</html>`;
}

export function printExecutiveBriefing(html: string): boolean {
  const popup = window.open("", "_blank", "noopener,noreferrer");
  if (!popup) return false;
  popup.document.open();
  popup.document.write(html);
  popup.document.close();
  popup.focus();
  window.setTimeout(() => {
    popup.print();
  }, 250);
  return true;
}

export function downloadExecutiveBriefingHtml(
  html: string,
  title: string,
  period?: string,
): void {
  const safeName = `${title}_${textOr(period, "report")}_经营简报.html`.replace(
    /[\\/:*?"<>|]+/g,
    "_",
  );
  const blob = new Blob([html], { type: "text/html;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = safeName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export function briefingTitleFor(published?: Published): string {
  return textOr(published?.title, "业务技能试跑分析简报");
}
