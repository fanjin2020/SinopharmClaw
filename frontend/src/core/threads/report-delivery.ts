import type { ReportFormat } from "@/core/agents/types";

// 消息只收窄页面提供的格式，不能作为权限凭据。历史普通回答仍可导出正文。
export function canExportAnswer(meta?: Record<string, unknown>) {
  return (
    !meta?.personal_profile &&
    !meta?.delivery_blocked &&
    !meta?.report_download &&
    meta?.export_allowed !== false &&
    (!meta?.studio_evidence || meta.export_allowed === true)
  );
}

export function answerReportOptions(
  meta: Record<string, unknown> | undefined,
  allowed: readonly ReportFormat[] = [],
) {
  const declared = meta?.export_formats;
  const formats = canExportAnswer(meta)
    ? allowed.filter(
        (format) =>
          declared === undefined ||
          (Array.isArray(declared) && declared.includes(format)),
      )
    : [];
  const verified =
    meta?.studio_evidence === true ||
    (typeof meta?.statistics_ref === "string" && !!meta.statistics_ref.trim());
  return { formats, preview: verified && formats.includes("pdf") };
}

export function reportFilename(
  header: string | null,
  fallback: string,
  format: string,
) {
  const encoded = header?.match(/(?:^|;)\s*filename\*=UTF-8''([^;]+)/i)?.[1];
  const plain = header?.match(/(?:^|;)\s*filename=(?:"([^"]+)"|([^;]+))/i);
  let name = (plain?.[1] ?? plain?.[2] ?? "").trim();
  if (encoded) {
    try {
      name = decodeURIComponent(encoded);
    } catch {
      // 非法编码时使用合法的普通文件名。
    }
  }
  if (
    name.length > 0 &&
    name.length <= 160 &&
    !/[\u202a-\u202e\u2066-\u2069]/u.test(name) &&
    !Array.from(name).some((char) => {
      const code = char.charCodeAt(0);
      return code < 32 || code === 127 || '<>:"/\\|?*'.includes(char);
    }) &&
    name.toLowerCase().endsWith("." + format.toLowerCase())
  ) {
    return name;
  }
  return fallback;
}
