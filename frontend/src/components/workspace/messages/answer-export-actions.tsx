import { ChartColumnIcon, LoaderIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { reportFormats, type ReportFormat } from "@/core/agents/types";
import { gatewayFetch } from "@/core/api/gateway-request";
import { useI18n } from "@/core/i18n/hooks";
import { reportFilename } from "@/core/threads/report-delivery";

export { canExportAnswer } from "@/core/threads/report-delivery";

export function AnswerExportActions({
  threadId,
  messageId,
  formats = reportFormats,
  showPreview = false,
}: {
  threadId: string;
  messageId: string;
  formats?: readonly ReportFormat[];
  showPreview?: boolean;
}) {
  const { t } = useI18n();
  const [pending, setPending] = useState<ReportFormat | null>(null);
  const copy = t.agents.databaseCapabilities;
  const [preview, setPreview] = useState<string | null>(null);
  const canPreview = showPreview && formats.includes("pdf");
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  useEffect(() => {
    if (preview) return () => URL.revokeObjectURL(preview);
  }, [preview]);

  async function download(format: ReportFormat, inline = false) {
    if (pending) return;
    setPending(format);
    try {
      // 只发送会话和消息标识。下载时由网关复核权限并从可见历史中取原文。
      const params = new URLSearchParams({ message_id: messageId, format });
      const response = await gatewayFetch(
        "/api/threads/{thread_id}/report",
        { cache: "no-store" },
        { thread_id: threadId },
        `?${params.toString()}`,
      );
      if (!active.current) return;
      if (
        !response.ok ||
        !response.headers.get("content-disposition")?.startsWith("attachment")
      ) {
        const reason = response.headers.get("X-Report-Error");
        if (response.status === 403) toast.error(copy.denied);
        else if (response.status === 404) toast.error(copy.unavailable);
        else if (response.status === 409)
          toast.error(reason === "pending" ? copy.pending : copy.stale);
        else if (response.status === 422 && reason === "limit") {
          const choices = formats
            .filter((other) => other !== format)
            .map((other) => copy[other])
            .join(" / ");
          toast.error(choices ? copy.alternative(choices) : copy.limit);
        } else toast.error(copy.failed);
        return;
      }
      const file = await response.blob();
      if (!active.current) return;
      if (!file.size) {
        toast.error(copy.failed);
        return;
      }
      if (inline) {
        // 复用下载接口的权限校验。仅允许网关返回的 PDF 进入预览，关闭后释放内存。
        if (file.type.split(";")[0] !== "application/pdf") {
          toast.error(copy.failed);
          return;
        }
        setPreview(URL.createObjectURL(file));
        return;
      }
      const url = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = url;
      link.download = reportFilename(
        response.headers.get("Content-Disposition"),
        `${copy.filename}.${format}`,
        format,
      );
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
      {canPreview && (
        <>
          <Button
            size="sm"
            type="button"
            variant="outline"
            disabled={pending !== null}
            onClick={() => void download("pdf", true)}
            className="h-7 gap-1 rounded-md border-teal-600/30 px-2 text-xs text-teal-700 dark:text-teal-300"
          >
            <ChartColumnIcon className="size-3.5" />
            {copy.preview}
          </Button>
          <Dialog
            open={!!preview}
            onOpenChange={(open) => !open && setPreview(null)}
          >
            <DialogContent
              className="flex h-[90dvh] flex-col gap-3 p-4 sm:max-w-[min(94vw,1040px)]"
              aria-describedby={undefined}
            >
              <DialogTitle>{copy.preview}</DialogTitle>
              {preview && (
                <iframe
                  title={copy.preview}
                  className="min-h-0 w-full flex-1 rounded-md border"
                  src={preview}
                />
              )}
            </DialogContent>
          </Dialog>
        </>
      )}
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
