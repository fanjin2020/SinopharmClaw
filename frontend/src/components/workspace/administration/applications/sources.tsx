"use client";

import { useQuery } from "@tanstack/react-query";
import { Globe, Database, Cable } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { useI18n } from "@/core/i18n/hooks";
import {
  applicationLink,
  withAdminScope,
  type DictionarySection,
} from "@/core/organization/admin-links";
import {
  kinds,
  sourcePath,
  type Knowledge,
  type Source,
  type SourceKind,
  type EditorProps,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { CatalogReview } from "./catalog-review";
import { DatabaseAccess } from "./database-access";
import { DatabaseRow, type DictionaryTab } from "./database-row";
import { HealthScorecard } from "./health-scorecard";
import { IntelligenceDesk } from "./intelligence-desk";
import { KnowledgeEditor } from "./knowledge-editor";
import { SourceEditor } from "./source-editor";

const icons = { web: Globe, api: Cable, database: Database };
type SourceTab = "sources" | "joint" | "quality" | "knowledge" | "metrics";

export function Sources({
  tab = "sources",
  onDirtyChange,
  onWorkingChange,
  requestedSource,
  requestedMetric,
  requestedSection,
  onSourceChange,
  ...props
}: EditorProps & {
  tab?: SourceTab;
  onDirtyChange?: (value: boolean) => void;
  onWorkingChange?: (value: boolean) => void;
  requestedSource?: string;
  requestedMetric?: string;
  requestedSection?: DictionarySection;
  onSourceChange?: (source?: string, section?: DictionarySection) => void;
}) {
  const { app, refresh } = props;
  const { user } = useAuth();
  const [editor, open] = useState<{ kind: SourceKind; source?: Source }>();
  const [access, setAccess] = useState<{ host?: string; port?: number }>();
  const [verified, setVerified] = useState<Record<string, number>>({});
  const [jointOpened, setJointOpened] = useState(tab === "joint");
  const live = useRef(false);
  const currentTab = useRef(tab);
  const currentSource = useRef(requestedSource);
  const [dictionaryWorking, setDictionaryWorking] = useState(false);
  const reportWorking = useCallback(
    (value: boolean) => {
      setDictionaryWorking(value);
      onWorkingChange?.(value);
    },
    [onWorkingChange],
  );
  const [dictionaryDirty, setDictionaryDirty] = useState(false);
  const reportDirty = useCallback(
    (value: boolean) => {
      setDictionaryDirty(value);
      onDirtyChange?.(value);
    },
    [onDirtyChange],
  );
  useEffect(() => {
    currentTab.current = tab;
    currentSource.current = requestedSource;
  }, [tab, requestedSource]);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const [knowledge, show] = useState<{
    source: Source;
    initial: Knowledge;
    initialTab?: DictionarySection;
  }>();
  const [published, setPublished] = useState<Source>();
  const locator =
    tab !== "joint" && tab !== "quality" ? requestedSource : undefined;
  const matchingSource = locator
    ? app.sources.find(
        (source) =>
          source.id === locator && source.kind !== "web" && source.has_draft,
      )
    : undefined;
  const local =
    knowledge && (!onSourceChange || knowledge.source.id === locator)
      ? knowledge
      : undefined;
  const restored = useQuery({
    queryKey: ["admin-source-location", user?.id, app.id, locator],
    enabled: !!matchingSource && !local,
    retry: false,
    queryFn: ({ signal }) =>
      directoryApi<Knowledge>(
        `${sourcePath(app.id, locator!)}/knowledge`,
        "GET",
        undefined,
        signal,
      ),
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const active =
    local ??
    (matchingSource &&
    !restored.isFetching &&
    !restored.isError &&
    restored.data
      ? {
          source: matchingSource,
          initial: restored.data,
          initialTab: requestedSection,
        }
      : undefined);
  function openKnowledge(
    source: Source,
    initial: Knowledge,
    initialTab?: DictionaryTab,
  ) {
    if (!live.current || currentTab.current !== tab) return;
    show({ source, initial, initialTab });
    setPublished(undefined);
    onSourceChange?.(
      source.id,
      initialTab ?? (tab === "metrics" ? "metrics" : "fields"),
    );
  }
  function isCurrentSource() {
    return (
      live.current &&
      currentTab.current === tab &&
      currentSource.current === requestedSource
    );
  }
  function close() {
    if (!isCurrentSource()) return;
    show(undefined);
    onSourceChange?.();
  }
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<{ id: string; message: string }>();
  async function action(
    source: Source,
    kind: "verify" | "learn" | "knowledge" | "remove" | "retry",
  ) {
    if (
      kind === "remove" &&
      !window.confirm(
        "移除“" +
          source.name +
          "”及该来源的字段字典？不会删除业务数据库中的数据。",
      )
    )
      return;
    setBusy(source.id);
    setError(undefined);
    const path = sourcePath(app.id, source.id);
    try {
      if (kind === "retry") {
        await directoryApi(`${path}/learn?revision=${source.revision}`, "POST");
        await refresh();
        toast.success("核验完成，请检查发布状态");
      } else if (kind === "learn" || kind === "knowledge") {
        const initial =
          kind === "learn"
            ? await directoryApi<Knowledge>(`${path}/learn`, "POST")
            : await directoryApi<Knowledge>(`${path}/knowledge`);
        if (kind === "learn") await refresh();
        openKnowledge(source, initial);
      } else if (kind === "verify") {
        const result = await directoryApi<{ message: string }>(
          `${path}/verify`,
          "POST",
        );
        if (source.kind === "api")
          setVerified((current) => ({
            ...current,
            [source.id]: source.revision,
          }));
        toast.success(result.message);
      } else {
        await directoryApi(`${path}/remove`, "POST", {
          revision: source.revision,
        });
        await refresh();
        toast.success("来源已移除");
      }
    } catch (e) {
      if (kind === "retry") await refresh().catch(() => undefined);
      setError({
        id: source.id,
        message: e instanceof Error ? e.message : "操作失败",
      });
    } finally {
      setBusy("");
    }
  }
  if (active)
    return (
      <div className="space-y-4">
        {onSourceChange && (
          <label className="flex max-w-sm flex-wrap items-center gap-2 text-sm font-medium">
            业务数据源
            <select
              className="bg-background min-w-0 flex-1 rounded-md border px-2 py-1.5"
              value={active.source.id}
              disabled={dictionaryWorking}
              onChange={(event) => {
                if (
                  dictionaryDirty &&
                  !window.confirm(
                    "字典或指标草稿尚未保存，确认放弃并切换来源？",
                  )
                )
                  return;
                setPublished(undefined);
                show(undefined);
                onSourceChange(event.target.value, "fields");
              }}
            >
              {app.sources
                .filter(
                  (candidate) =>
                    candidate.kind !== "web" &&
                    (candidate.has_draft || candidate.id === active.source.id),
                )
                .map((candidate) => (
                  <option key={candidate.id} value={candidate.id}>
                    {candidate.name}
                  </option>
                ))}
            </select>
          </label>
        )}
        <KnowledgeEditor
          {...props}
          {...active}
          initialTab={requestedSection ?? active.initialTab}
          key={
            active.source.id +
            "/" +
            (requestedMetric ?? "") +
            "/" +
            (requestedSection ?? active.initialTab ?? "")
          }
          initialMetric={requestedMetric}
          onDirtyChange={reportDirty}
          onWorkingChange={reportWorking}
          startOnMetrics={tab === "metrics"}
          onPublished={() => {
            if (isCurrentSource()) setPublished(active.source);
          }}
          close={close}
        />
      </div>
    );
  if (locator && matchingSource && restored.isFetching) {
    return <p role="status">正在打开所选业务数据源…</p>;
  }
  const guidance = (
    <>
      {locator && (
        <p role="alert" className="flex flex-wrap items-center gap-2 text-sm">
          {matchingSource
            ? "数据源字典加载失败。"
            : "链接指定的数据源或字典已不可用。"}
          <Button type="button" variant="outline" size="sm" onClick={close}>
            返回来源列表
          </Button>
          {matchingSource && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void restored.refetch()}
            >
              重试
            </Button>
          )}
        </p>
      )}
      {published && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm"
        >
          字典和指标已发布
          <Button size="sm" variant="outline" asChild>
            <Link
              href={withAdminScope(ADMIN_PAGES.roles, {
                app: app.id,
                source: published.id,
              })}
            >
              核对角色权限
            </Link>
          </Button>
          {published.kind !== "web" && (
            <Button size="sm" variant="outline" asChild>
              <Link
                href={withAdminScope(ADMIN_PAGES.studio, {
                  app: app.id,
                  source: published.id,
                })}
              >
                前往工坊登记资产
              </Link>
            </Button>
          )}
        </div>
      )}
    </>
  );
  if (tab === "quality") {
    return (
      <div className="space-y-4">
        <HealthScorecard
          aid={app.id}
          onOpen={(target) => {
            if (target === "quality") {
              document
                .getElementById("application-quality-cases")
                ?.scrollIntoView();
            } else if (target === "roles") {
              window.location.assign(
                withAdminScope(ADMIN_PAGES.roles, { app: app.id }),
              );
            } else {
              window.history.pushState(
                null,
                "",
                applicationLink(target, { app: app.id }),
              );
            }
          }}
        />
        <div id="application-quality-cases">
          <IntelligenceDesk aid={app.id} tab="quality" />
        </div>
        <Button variant="outline" size="sm" asChild>
          <Link href={withAdminScope(ADMIN_PAGES.studio, { app: app.id })}>
            前往业务技能工坊
          </Link>
        </Button>
      </div>
    );
  }
  if (tab !== "sources") {
    return (
      <div className="space-y-4">
        {guidance}
        <DictionaryList
          sources={app.sources}
          busy={!!busy}
          error={error?.message ?? ""}
          open={(source) => void action(source, "knowledge")}
        />
        {!app.sources.some(
          (source) => source.kind !== "web" && source.has_draft,
        ) && (
          <Button variant="outline" size="sm" asChild>
            <Link href={applicationLink("sources", { app: app.id })}>
              前往数据连接与选表
            </Link>
          </Button>
        )}
        <details
          open={tab === "joint" || undefined}
          onToggle={(event) => {
            if (event.currentTarget.open) setJointOpened(true);
          }}
          className="space-y-3 rounded-xl border p-4"
        >
          <summary className="cursor-pointer font-medium">联合指标</summary>
          {(jointOpened || tab === "joint") && (
            <IntelligenceDesk aid={app.id} tab="joint" />
          )}
        </details>
      </div>
    );
  }
  return (
    <div className="space-y-6">
      {guidance}
      {access && (
        <DatabaseAccess
          {...props}
          target={
            access.host ? { host: access.host, port: access.port! } : undefined
          }
          close={() => setAccess(undefined)}
        />
      )}
      {editor && (
        <SourceEditor {...props} {...editor} close={() => open(undefined)} />
      )}
      <p className="text-muted-foreground text-sm">
        按每个来源的提示完成接入。数据库需选表，API
        根据验证后的响应学习字段，网页用于登记资料地址。
      </p>
      {(["database", "web", "api"] as const).map((kind) => {
        const Icon = icons[kind];
        const sources = app.sources.filter((x) => x.kind === kind);
        return (
          <section className="rounded-xl border" key={kind}>
            <div className="bg-muted/40 flex flex-wrap items-center justify-between gap-2 rounded-t-xl p-3">
              <h3 className="flex items-center gap-2 text-sm font-semibold">
                <Icon size={16} />
                {kinds[kind]} · {sources.length}
              </h3>
              <div className="flex flex-wrap gap-2">
                {kind === "database" && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setAccess({})}
                  >
                    管理访问地址
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busy}
                  onClick={() => open({ kind })}
                >
                  新增{kinds[kind]}
                </Button>
              </div>
            </div>
            {sources.length === 0 && (
              <p className="text-muted-foreground p-4 text-sm">
                尚未添加{kinds[kind]}
              </p>
            )}
            {sources.map((src) =>
              kind === "database" ? (
                <DatabaseRow
                  key={src.id}
                  {...props}
                  source={src}
                  edit={() => open({ kind, source: src })}
                  authorize={() =>
                    setAccess({ host: src.host, port: src.port })
                  }
                  manage={(initial, initialTab) =>
                    openKnowledge(src, initial, initialTab)
                  }
                />
              ) : (
                <div
                  key={src.id}
                  className="flex flex-wrap items-center justify-between gap-2 border-t p-3 text-sm"
                >
                  <div>
                    <strong>{src.name}</strong>
                    {error?.id === src.id && (
                      <p role="alert" className="text-destructive text-sm">
                        {error.message}
                      </p>
                    )}
                    <p className="text-muted-foreground mt-1 text-xs">
                      {busy === src.id
                        ? "处理中…"
                        : !src.enabled
                          ? "已停用"
                          : kind === "web"
                            ? "资料配置"
                            : src.published
                              ? "字典已发布"
                              : src.has_draft
                                ? "待审核"
                                : src.connection === "system-hr"
                                  ? "系统人力库"
                                  : "待学习"}{" "}
                      · {src.keywords?.join("、") || "无附加关键词"}
                    </p>
                    <CatalogReview
                      source={src}
                      disabled={!!busy || !src.enabled}
                      retry={() => void action(src, "retry")}
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {kind === "api" && src.has_draft ? (
                      <Button
                        size="sm"
                        disabled={!!busy}
                        onClick={() => void action(src, "knowledge")}
                      >
                        审核字段与指标
                      </Button>
                    ) : kind === "api" && verified[src.id] === src.revision ? (
                      <Button
                        size="sm"
                        disabled={!!busy || !src.enabled}
                        onClick={() => void action(src, "learn")}
                      >
                        学习响应字段
                      </Button>
                    ) : (
                      <Button
                        size="sm"
                        variant={kind === "api" ? "default" : "outline"}
                        disabled={!!busy || !src.enabled}
                        onClick={() => void action(src, "verify")}
                      >
                        {kind === "web" ? "检查网页链接" : "验证接口"}
                      </Button>
                    )}
                    {kind === "api" && src.has_draft && (
                      <details className="space-y-2">
                        <summary className="cursor-pointer text-sm">
                          更多操作
                        </summary>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={!!busy || !src.enabled}
                          onClick={() => void action(src, "verify")}
                        >
                          验证接口
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={!!busy || !src.enabled}
                          onClick={() => void action(src, "learn")}
                        >
                          增量学习
                        </Button>
                      </details>
                    )}
                    <Button
                      disabled={!!busy}
                      size="sm"
                      variant="ghost"
                      onClick={() => open({ kind, source: src })}
                    >
                      编辑
                    </Button>
                    <Button
                      disabled={!!busy}
                      size="sm"
                      variant="ghost"
                      className="text-destructive"
                      onClick={() => void action(src, "remove")}
                    >
                      移除
                    </Button>
                  </div>
                </div>
              ),
            )}
          </section>
        );
      })}
    </div>
  );
}

// 字段与指标属于具体来源。只列当前应用已有字典的来源，选定后再读取内容。
function DictionaryList({
  sources,
  busy,
  error,
  open,
}: {
  sources: Source[];
  busy: boolean;
  error: string;
  open: (source: Source) => void;
}) {
  const { t } = useI18n();
  const nav = t.administration.navigation;
  const available = sources.filter(
    (source) => source.kind !== "web" && source.has_draft,
  );
  if (!available.length)
    return (
      <p role="status" className="text-muted-foreground text-sm">
        {nav.noSource}
      </p>
    );
  return (
    <>
      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      <ul className="divide-y rounded-lg border">
        {available.map((source) => (
          <li
            key={source.id}
            className="flex flex-wrap items-center justify-between gap-2 p-3"
          >
            <span className="text-sm">
              {source.name} · {kinds[source.kind]}
              {source.saved_at && (
                <span className="text-muted-foreground block text-xs">
                  草稿已保存 ·{" "}
                  {new Date(source.saved_at).toLocaleString("zh-CN")}
                </span>
              )}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => open(source)}
            >
              {nav.openSource}
              <span className="sr-only">{source.name}</span>
            </Button>
          </li>
        ))}
      </ul>
    </>
  );
}
