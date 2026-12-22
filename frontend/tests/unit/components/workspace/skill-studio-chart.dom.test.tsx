import { expect, test } from "@rstest/core";
import { fireEvent, render, screen, within } from "@testing-library/react";

import { EvidenceChart } from "@/components/workspace/skill-studio/evidence-chart";

test("双轴分别显示金额与比率刻度，数据点可定位证据行", () => {
  render(
    <EvidenceChart
      evidencePrefix="trial-"
      inlineEvidence
      chart={{
        kind: "dual",
        title: "销售额和同比",
        unit: "元",
        labels: ["甲公司", "乙公司"],
        series: [
          { name: "销售额", ids: ["s1.1", "s1.2"], values: ["8", "12"] },
          { name: "同比", ids: ["s1.3", "s1.4"], values: ["-25", "50"] },
        ],
      }}
    />,
  );
  const chart = within(screen.getByRole("group", { name: "销售额和同比" }));
  expect(chart.getByText("12 元")).toBeTruthy();
  expect(chart.getByText("50%")).toBeTruthy();
  const point = chart.getByRole("link", { name: "查看证据 s1.4 · 乙公司" });
  expect(point.getAttribute("href")).toBe("#trial-s1.4");
  fireEvent.click(point);
  expect(document.activeElement?.id).toBe("trial-s1.4");
});
