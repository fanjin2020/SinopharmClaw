import { expect, test } from "@rstest/core";

import {
  answerReportOptions,
  reportFilename,
} from "@/core/threads/report-delivery";

test("按核验类型及允许格式展示报告操作，普通回答保留文件导出", () => {
  const formats = ["pdf", "docx"] as const;
  expect(answerReportOptions({ title: "月报" }, formats).preview).toBe(false);
  expect(answerReportOptions({ statistics_ref: "ref" }, formats).preview).toBe(
    true,
  );
  const report = {
    studio_evidence: true,
    export_allowed: true,
    export_formats: ["xlsx", "docx"],
  };
  expect(answerReportOptions(report, formats)).toEqual({
    formats: ["docx"],
    preview: false,
  });
  expect(
    answerReportOptions({ ...report, export_formats: [] }, formats).formats,
  ).toEqual([]);
  expect(
    answerReportOptions({ ...report, delivery_blocked: true }, formats).formats,
  ).toEqual([]);
  expect(
    answerReportOptions({ studio_evidence: true }, formats).formats,
  ).toEqual([]);
});

test("优先使用下载件主题及期间，拒绝跨目录、伪扩展名与双向控制符", () => {
  const filename = (name: string) =>
    reportFilename(
      "attachment; filename*=UTF-8''" + encodeURIComponent(name),
      "默认.pdf",
      "pdf",
    );
  expect(filename("销售额-2026-01.pdf")).toBe("销售额-2026-01.pdf");
  for (const name of ["../a.pdf", "a.pdf.exe", "a\u202e.exe.pdf"]) {
    expect(filename(name)).toBe("默认.pdf");
  }
});
