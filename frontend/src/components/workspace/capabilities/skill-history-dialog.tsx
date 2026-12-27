"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useI18n } from "@/core/i18n/hooks";
import {
  loadSkillHistory,
  rollbackCustomSkill,
  type SkillHistorySnapshot,
  SkillRequestError,
} from "@/core/skills/api";
import { restorableVersions, skillDocumentDiff } from "@/core/skills/history";
import { refreshSkillViews } from "@/core/skills/refresh";
import { cn } from "@/lib/utils";

export default function SkillHistoryDialog({
  name,
  userId,
  onClose,
}: {
  name: string;
  userId: string;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const { t, locale } = useI18n();
  const copy = t.settings.skills;
  const [snapshot, setSnapshot] = useState<SkillHistorySnapshot | null>(null);
  const [selection, setSelection] = useState(0);
  const [confirm, setConfirm] = useState(false);
  const [saving, setSaving] = useState(false);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState<
    | "historyDenied"
    | "historyConflict"
    | "historyBlocked"
    | "historyFailed"
    | null
  >(null);
  const active = useRef<AbortController | null>(null);

  // 正文只在当前弹窗中存活。用户或技能更换时由父组件的 key 销毁。
  useEffect(() => {
    const controller = new AbortController();
    active.current = controller;
    void loadSkillHistory(name, controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setSnapshot(data);
      },
      () => {
        if (!controller.signal.aborted) setError("historyDenied");
      },
    );
    return () => controller.abort();
  }, [name, retry]);

  const versions = useMemo(
    () => (snapshot ? restorableVersions(snapshot) : []),
    [snapshot],
  );
  const version = versions[selection];
  const lines = useMemo(
    () =>
      snapshot && version && snapshot.current_content !== version.content
        ? skillDocumentDiff(snapshot.current_content, version.content)
        : [],
    [snapshot, version],
  );

  async function restore() {
    const signal = active.current?.signal;
    if (!snapshot || !version || !signal || signal.aborted || saving) return;
    setSaving(true);
    try {
      await rollbackCustomSkill(name, version.index, snapshot.revision, signal);
      if (signal.aborted) return;
      toast.success(copy.historySuccess);
      onClose();
    } catch (err) {
      if (signal.aborted) return;
      const status = err instanceof SkillRequestError ? err.status : 0;
      setSnapshot(null);
      setConfirm(false);
      setSelection(0);
      setError(
        status === 409
          ? "historyConflict"
          : status === 403 || status === 404
            ? "historyDenied"
            : status === 400
              ? "historyBlocked"
              : "historyFailed",
      );
    } finally {
      if (!signal.aborted) {
        setSaving(false);
        void refreshSkillViews(client);
        void client.invalidateQueries({
          queryKey: ["skill-diagnostics", userId],
        });
      }
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !saving && onClose()}>
      <DialogContent
        showCloseButton={!saving}
        className="max-h-[90vh] overflow-y-auto sm:max-w-3xl"
      >
        <DialogHeader>
          <DialogTitle className="break-all">
            {copy.historyTitle} · {name}
          </DialogTitle>
          <DialogDescription>{copy.historyHint}</DialogDescription>
        </DialogHeader>
        {error ? (
          <div role="alert" className="space-y-2 text-sm">
            <p>{copy[error]}</p>
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                setError(null);
                setRetry((value) => value + 1);
              }}
            >
              {t.extensions.retry}
            </Button>
          </div>
        ) : !snapshot ? (
          <p role="status">{t.common.loading}</p>
        ) : !version ? (
          <p>{copy.historyEmpty}</p>
        ) : (
          <>
            <select
              aria-label={copy.historyTitle}
              className="bg-background h-10 w-full min-w-0 rounded-md border px-2 text-sm"
              value={selection}
              disabled={saving}
              onChange={(event) => {
                setSelection(Number(event.target.value));
                setConfirm(false);
              }}
            >
              {versions.map((item, index) => (
                <option key={item.index} value={index}>
                  #{item.index + 1} ·{" "}
                  {item.ts && Number.isFinite(Date.parse(item.ts))
                    ? new Date(item.ts).toLocaleString(locale) + " · "
                    : ""}
                  {item.rollback ? copy.historyRollback : copy.historyBefore}
                </option>
              ))}
            </select>
            <p className="text-muted-foreground text-xs">
              {lines.length ? copy.historyDiff : copy.historySame}
            </p>
            {lines.length > 0 && (
              <pre
                key={version.index}
                tabIndex={0}
                className="bg-muted max-h-[42vh] overflow-auto rounded-md p-2 text-xs break-all whitespace-pre-wrap"
              >
                {lines.map((line, index) => (
                  <span
                    key={index}
                    className={cn(
                      "block min-h-4 px-1",
                      line.startsWith("−") && "bg-rose-500/15",
                      line.startsWith("+") && "bg-emerald-500/15",
                    )}
                  >
                    {line}
                  </span>
                ))}
              </pre>
            )}
            {confirm && <p role="status">{copy.historyWarning}</p>}
            <DialogFooter>
              <Button
                variant="outline"
                disabled={saving}
                onClick={() => (confirm ? setConfirm(false) : onClose())}
              >
                {t.common.cancel}
              </Button>
              <Button
                disabled={saving || !lines.length}
                onClick={() => (confirm ? void restore() : setConfirm(true))}
              >
                {saving
                  ? t.common.loading
                  : confirm
                    ? copy.historyConfirm
                    : copy.historyRestore}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
