import { describe, expect, test } from "@rstest/core";

import type {
  Published,
  Result,
} from "@/components/workspace/skill-studio/api";
import { buildExecutiveBriefingHtml } from "@/components/workspace/skill-studio/briefing-export";
import { buildSubscriptionPrompt } from "@/components/workspace/skill-studio/subscribe-dialog";

describe("业务技能工坊第二批：定时订阅与带水印经营简报导出", () => {
  const sampleSkill: Published = {
    id: "studio-fin-rev",
    skill: "studio-fin-rev",
    agent_id: "agent-fin",
    agent_name: "财务经营分析助手",
    title: "月度营收与利润趋势简报",
    purpose: "按公司监控月度营收及同比变化",
    revision: 2,
    automatic: true,
    charts: [],
  };

  test("定时订阅提示词准确包含技能名、期间策略与对比方式", () => {
    const prompt = buildSubscriptionPrompt(
      sampleSkill,
      "latest_closed",
      "同比",
    );
    expect(prompt).toContain("月度营收与利润趋势简报");
    expect(prompt).toContain("studio-fin-rev");
    expect(prompt).toContain("最新已关账月份");
    expect(prompt).toContain("同比");
  });

  test("经营简报 HTML 包含防伪核验水印、图表、制度红线并严格转义特殊字符", () => {
    const result: Result = {
      status: "available",
      mode: "live",
      proof: "proof-abc123456789xyz",
      export_allowed: true,
      companies: [],
      cells: [
        {
          id: "E01",
          asset_id: "a1",
          version: 1,
          label: "营业收入",
          period: "2026-11",
          dimension: "公司",
          group: "华东<公司>",
          value: "1280.50",
          unit: "万元",
          state: "value",
        },
        {
          id: "E02",
          asset_id: "a1",
          version: 1,
          label: "营业收入",
          period: "2026-12",
          dimension: "公司",
          group: "华南公司",
          value: null,
          unit: "万元",
          state: "pending",
        },
      ],
      citations: [
        {
          title: "预算管理制度 2026 版",
          page: 10,
          clause: "第十条",
          review: ["E01"],
        },
      ],
    };

    const html = buildExecutiveBriefingHtml({
      title: "月度营收简报<测试>",
      purpose: "管理层经营复核",
      agentName: "财务助手",
      exporterName: "张伟",
      request: {
        mode: "live",
        month: "2026-11",
        comparison: "同比",
        companies: [],
        perspective: "self",
      },
      result,
      chartSvgs: [
        '<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>',
      ],
      exportedAt: new Date("2026-12-24T09:30:00Z"),
    });

    expect(html).toContain("国药云智 · 授权核验经营分析简报");
    expect(html).toContain("proof-abc123456789xyz");
    expect(html).toContain("data:image/svg+xml");
    expect(html).toContain("月度营收简报&lt;测试&gt;");
    expect(html).toContain("华东&lt;公司&gt;");
    expect(html).toContain("待结账");
    expect(html).toContain("预算管理制度 2026 版");
    expect(html).toContain('<rect width="10" height="10"/>');
  });
});
