"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import type {
  DatabaseTarget,
  EditorProps,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

export function DatabaseAccess({
  app,
  refresh,
  target,
  close,
}: EditorProps & {
  target?: { host: string; port: number };
  close: () => void;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const targets = (app.database_targets ?? []).filter(
    (entry) =>
      !target || (entry.host === target.host && entry.port === target.port),
  );
  async function update(target: DatabaseTarget) {
    const { host, port, revision, enabled } = target;
    if (
      !window.confirm(
        (enabled ? "停用" : "批准") +
          "“" +
          app.name +
          "”访问 " +
          host +
          " 端口 " +
          port +
          "？该应用中使用此地址的所有数据库连接都会受影响。",
      )
    )
      return;
    setPending(true);
    setError("");
    try {
      await directoryApi(
        `applications/${encodeURIComponent(app.id)}/database-targets`,
        "PUT",
        { host, port, revision, enabled: !enabled },
      );
      await refresh();
      toast.success(enabled ? "已停用该地址" : "已批准该地址，请验证连接");
      if (target && !enabled) close();
    } catch (e) {
      setError(e instanceof Error ? e.message : "授权更新失败");
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) close();
      }}
    >
      <DialogContent
        className="max-h-[88dvh] overflow-y-auto sm:max-w-2xl"
        showCloseButton={!pending}
      >
        <DialogHeader>
          <DialogTitle>数据源访问授权</DialogTitle>
          <DialogDescription>
            {app.name} ·
            只控制本应用能连接的服务器和端口。数据可见范围仍由部门、业务角色和字段授权决定。
          </DialogDescription>
        </DialogHeader>
        {!targets.length && (
          <p className="text-muted-foreground text-sm">
            请先保存外部数据库连接。内置库无需批准地址。
          </p>
        )}
        {targets.map((target) => {
          const related = app.sources.filter(
            (s) =>
              s.kind === "database" &&
              s.host === target.host &&
              s.port === target.port,
          );
          return (
            <div
              key={JSON.stringify([target.host, target.port])}
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-sm"
            >
              <div className="min-w-0 space-y-1 break-all">
                <strong>
                  {target.host} · 端口 {target.port}
                </strong>
                <p className="text-muted-foreground text-xs">
                  {related.map((s) => s.name).join("、") || "已无关联连接"}
                </p>
                <p
                  className={
                    target.active
                      ? "text-emerald-700 dark:text-emerald-400"
                      : "text-muted-foreground"
                  }
                >
                  {target.blocked
                    ? "超出部署清单，请联系部署管理员核对"
                    : target.active
                      ? "已批准"
                      : target.revision
                        ? "已停用"
                        : "待批准"}
                </p>
              </div>
              <Button
                size="sm"
                variant={target.enabled ? "outline" : "default"}
                disabled={
                  pending ||
                  (!target.enabled && (target.blocked || !related.length))
                }
                onClick={() => void update(target)}
              >
                {target.enabled ? "停用访问" : "批准访问"}
              </Button>
            </div>
          );
        })}
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        <div className="flex justify-end">
          <Button variant="outline" disabled={pending} onClick={close}>
            完成
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
