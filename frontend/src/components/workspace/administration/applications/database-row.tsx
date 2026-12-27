"use client";

import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { withAdminScope } from "@/core/organization/admin-links";
import {
  sourcePath,
  type EditorProps,
  type Knowledge,
  type Source,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { CatalogReview } from "./catalog-review";
import { DatabaseBrowser } from "./database-browser";
import { engines } from "./database-catalog";
import { describeImpact, type Impact } from "./impact";

export type DictionaryTab = "fields" | "relations" | "metrics";
type Operation =
  | "verify"
  | "retry"
  | "full"
  | "incremental"
  | "remove"
  | DictionaryTab;

function time(instant?: string | null) {
  return instant
    ? new Date(instant).toLocaleString("zh-CN", {
        dateStyle: "short",
        timeStyle: "short",
      })
    : "—";
}

export function DatabaseRow({
  app,
  source,
  refresh,
  manage,
  edit,
  authorize,
}: EditorProps & {
  source: Source;
  manage: (initial: Knowledge, tab: DictionaryTab) => void;
  edit: () => void;
  authorize: () => void;
}) {
  const [busy, setBusy] = useState<Operation>();
  const [error, setError] = useState("");
  const [browserOpen, setBrowserOpen] = useState(false);
  const target = app.database_targets?.find(
    (t) => t.host === source.host && t.port === source.port,
  );
  const builtin = source.connection === "system-hr";
  const engine = engines.find((e) => e.id === source.connection);
  const restricted = !!engine && !target?.active;
  const checks = source.last_check;
  const selected = source.selected_count ?? source.tables?.length ?? 0;
  // 旧连接可能已有选表或发布记录但没有最近验证记录，仍允许复查目录。
  const verified = checks?.ok ?? (!!selected || source.has_draft);
  const canBrowse = source.enabled && !restricted && verified;
  const ready = canBrowse && (!engine || !!selected);
  const hasDraft = source.has_draft;
  const next = !source.enabled
    ? { label: "编辑并启用", run: edit }
    : restricted
      ? target?.blocked || !target
        ? undefined
        : { label: "批准访问", run: authorize }
      : !verified
        ? { label: "验证连接", run: () => void run("verify") }
        : !ready
          ? { label: "浏览并选表", run: () => setBrowserOpen(true) }
          : hasDraft
            ? { label: "维护数据", run: () => void run("fields") }
            : { label: "准备字典", run: () => void run("full") };
  const hint =
    restricted && (target?.blocked || !target)
      ? target?.blocked
        ? "超出部署清单，请联系部署管理员核对服务器和端口。"
        : "未加载此地址的审批状态，请刷新连接列表。"
      : "";
  async function run(action: Operation) {
    setBusy(action);
    setError("");
    const path = sourcePath(app.id, source.id);
    try {
      let overview: Impact | undefined;
      if (action === "remove" || (action === "full" && hasDraft)) {
        if (source.published)
          overview = await directoryApi<Impact>(
            `${path}/impact?revision=${source.revision}`,
          );
        const warning =
          action === "remove"
            ? "移除“" + source.name + "”和对应字典？业务库中的表和数据会保留。"
            : "全量学习将重建草稿，未发布的字段说明、关联、指标会被重置。需要保留时请选择增量学习。继续？";
        if (
          !window.confirm(
            (overview ? describeImpact(overview) + "\n" : "") + warning,
          )
        )
          return;
      }
      if (action === "retry") {
        await directoryApi(`${path}/learn?revision=${source.revision}`, "POST");
        await refresh();
        toast.success("核验完成，请检查发布状态");
      } else if (action === "verify") {
        const result = await directoryApi<{ message: string }>(
          `${path}/verify`,
          "POST",
        );
        await refresh();
        toast.success(result.message);
      } else if (action === "remove") {
        await directoryApi(`${path}/remove`, "POST", {
          ...(overview ? { impact_stamp: overview.stamp } : {}),
          revision: source.revision,
        });
        await refresh();
        toast.success("来源已移除");
      } else if (action === "full" || action === "incremental") {
        const draft = await directoryApi<Knowledge>(
          `${path}/learn?mode=${action}&revision=${source.revision}`,
          "POST",
        );
        await refresh();
        toast.success(
          "已学习 " +
            Object.keys(draft.tables).length +
            " 个对象，请审核字段和关联",
        );
        manage(draft, "fields");
      } else {
        manage(await directoryApi<Knowledge>(`${path}/knowledge`), action);
      }
    } catch (e) {
      if (action === "verify" || action === "retry")
        await refresh().catch(() => undefined);
      setError(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy(undefined);
    }
  }
  const labels = {
    fields: "字段管理",
    relations: "关联管理",
    metrics: "指标管理",
  } as const;
  return (
    <article
      aria-label={source.name}
      className="space-y-3 border-t p-4 text-sm"
    >
      {browserOpen && (
        <DatabaseBrowser
          app={app}
          refresh={refresh}
          source={source}
          prepare={(draft) => manage(draft, "fields")}
          close={() => setBrowserOpen(false)}
        />
      )}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="font-semibold break-all">{source.name}</h4>
            {!source.enabled && (
              <span className="text-muted-foreground text-xs">已停用</span>
            )}
            <span className="bg-muted rounded px-2 py-0.5 text-xs">
              {restricted
                ? "未获授权"
                : !checks
                  ? "未验证"
                  : checks.ok
                    ? "连接正常"
                    : "验证失败"}
            </span>
            <span className="text-muted-foreground text-xs">
              {source.published
                ? "已有发布版本"
                : hasDraft
                  ? "待审核"
                  : ready
                    ? "待学习"
                    : "待选表"}
            </span>
          </div>
          <p className="text-muted-foreground text-xs break-all">
            {builtin
              ? "系统人力库 · SQLite"
              : engine
                ? [
                    engine.name,
                    source.database,
                    source.db_schema !== source.database
                      ? source.db_schema
                      : null,
                  ]
                    .filter(Boolean)
                    .join(" / ")
                : "已登记连接"}
            {source.keywords?.length ? " · " + source.keywords.join("、") : ""}
          </p>
        </div>
        <div className="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
          <span>
            已选 {selected || (!engine && !builtin ? "默认" : 0)} · 已学习{" "}
            {source.learned_count ?? 0}
          </span>
          {source.saved_at && <span>草稿已保存 {time(source.saved_at)}</span>}
          <span>上次验证 {time(checks?.checked_at)}</span>
          <span>上次学习 {time(source.learned_at)}</span>
        </div>
      </div>
      <CatalogReview
        source={source}
        disabled={!!busy || restricted || !source.enabled}
        retry={() => void run("retry")}
      />
      <div className="flex flex-wrap items-center gap-2">
        {next && (
          <Button size="sm" disabled={!!busy} onClick={next.run}>
            {next.label}
          </Button>
        )}
        {source.published && (
          <Button variant="outline" size="sm" asChild>
            <Link
              href={withAdminScope(ADMIN_PAGES.studio, {
                app: app.id,
                source: source.id,
              })}
            >
              用于业务技能
            </Link>
          </Button>
        )}
        <details className="flex-auto">
          <summary className="cursor-pointer py-1.5 text-sm">更多操作</summary>
          <div className="mt-2 flex flex-wrap gap-2 rounded-lg border p-2">
            {next?.label !== "验证连接" && (
              <Button
                size="sm"
                variant="outline"
                disabled={!!busy || restricted || !source.enabled}
                onClick={() => void run("verify")}
              >
                验证连接
              </Button>
            )}
            {next?.label !== "浏览并选表" && (
              <Button
                size="sm"
                variant="outline"
                disabled={!!busy || !canBrowse}
                onClick={() => setBrowserOpen(true)}
              >
                浏览并选表
              </Button>
            )}

            <div className="flex flex-wrap gap-1.5">
              <Button
                size="sm"
                variant={hasDraft ? "outline" : "default"}
                disabled={!!busy || !ready}
                onClick={() => void run("full")}
              >
                全量学习
              </Button>
              <Button
                size="sm"
                variant={hasDraft ? "default" : "outline"}
                disabled={!!busy || !ready || !hasDraft}
                onClick={() => void run("incremental")}
              >
                增量学习
              </Button>
            </div>
            <div className="flex flex-wrap gap-1">
              {(["fields", "relations", "metrics"] as const).map((tab) => (
                <Button
                  key={tab}
                  size="sm"
                  variant="ghost"
                  disabled={!!busy || restricted || !hasDraft}
                  onClick={() => void run(tab)}
                >
                  {labels[tab]}
                </Button>
              ))}
            </div>
            <div className="ml-auto flex">
              <Button
                size="sm"
                variant="ghost"
                disabled={!!busy}
                onClick={edit}
              >
                编辑
              </Button>
              <Button
                size="sm"
                variant="ghost"
                className="text-destructive"
                disabled={!!busy}
                onClick={() => void run("remove")}
              >
                移除
              </Button>
            </div>
          </div>
        </details>
      </div>
      {busy ? (
        <p role="status" className="text-muted-foreground text-xs">
          正在处理…
        </p>
      ) : (
        hint && <p className="text-muted-foreground text-xs">{hint}</p>
      )}
      {!busy && (error || (!checks?.ok && checks?.message)) && (
        <p role="alert" className="text-destructive break-words">
          {error || checks?.message}
        </p>
      )}
    </article>
  );
}
