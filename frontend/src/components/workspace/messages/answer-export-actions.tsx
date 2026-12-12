import { LoaderIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { reportFormats, type ReportFormat } from "@/core/agents/types";
import { fetch as fetchWithAuth } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
import { useI18n } from "@/core/i18n/hooks";

export function AnswerExportActions({
  threadId,
  messageId,
  formats = reportFormats,
}: {
  threadId: string;
  messageId: string;
  formats?: readonly ReportFormat[];
}) {
  const { t } = useI18n();
  const [pending, setPending] = useState<ReportFormat | null>(null);
  const copy = t.agents.databaseCapabilities;
  async function download(format: ReportFormat) {
    if (pending) return;
    setPending(format);
    try {
      // 只发送会话和消息标识。下载时由网关复核权限并从可见历史中取原文。
      const params = new URLSearchParams({ message_id: messageId, format });
      const response = await fetchWithAuth(
        `${getBackendBaseURL()}/api/threads/${encodeURIComponent(threadId)}/report?${params.toString()}`,
        { cache: "no-store" },
      );
      if (
        !response.ok ||
        !response.headers.get("content-disposition")?.startsWith("attachment")
      ) {
        toast.error(
          response.status === 403
            ? copy.denied
            : response.status === 404 || response.status === 409
              ? copy.unavailable
              : copy.failed,
        );
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `${copy.filename}.${format}`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      toast.error(copy.failed);
    } finally {
      setPending(null);
    }
  }
  return (
    <>
      {formats.map((format) => (
        <Button
          key={format}
          type="button"
          size="sm"
          variant="ghost"
          disabled={pending !== null}
          onClick={() => void download(format)}
          className="text-muted-foreground h-7 px-1.5 text-xs"
          aria-label={`${t.common.export} ${copy[format]}`}
        >
          {pending === format ? (
            <LoaderIcon className="size-3 animate-spin" />
          ) : null}
          {copy[format]}
        </Button>
      ))}
    </>
  );
}
