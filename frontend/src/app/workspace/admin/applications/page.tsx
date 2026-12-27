"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ApplicationSteps,
  applicationStepLabels,
} from "@/components/workspace/administration/applications/application-steps";
import { Sources } from "@/components/workspace/administration/applications/sources";
import { AudienceEditor } from "@/components/workspace/administration/audience-editor";
import { useAdministrationGuard } from "@/components/workspace/administration/navigation-guard";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  applicationLink,
  applicationView,
  applicationStep,
  dictionarySection,
  type DictionarySection,
  withAdminScope,
  type ApplicationView,
} from "@/core/organization/admin-links";
import { ORGANIZATION_QUERY_KEY } from "@/core/organization/api";
import {
  splitWords,
  type Application,
  type ManagedAgent,
} from "@/core/organization/applications";
import { audienceDelta } from "@/core/organization/audience";
import { directoryApi } from "@/core/organization/directory";

const blank: Application = {
  id: "",
  name: "",
  description: "",
  enabled: true,
  keywords: [],
  agents: {},
  sources: [],
  user_ids: [],
  company_ids: [],
  revision: 0,
};

export default function ApplicationPage() {
  const { user } = useAuth();
  const client = useQueryClient();
  const params = useSearchParams();
  const requestedApp = params?.get("app");
  const view = applicationView(params?.get("view") ?? null);
  const step = applicationStep(view);
  const section = dictionarySection(params?.get("section") ?? null);
  const source = params?.get("source") ?? undefined;
  const metric = params?.get("metric") ?? undefined;
  const [editingAgent, setEditingAgent] = useState("");
  const [draft, setDraft] = useState<Application>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [words, setWords] = useState("");
  const [fiscalMonth, setFiscalMonth] = useState("1");
  const [fiscalEffective, setFiscalEffective] = useState("");
  const [knowledgeDirty, setKnowledgeDirty] = useState(false);
  const [sourceWorking, setSourceWorking] = useState(false);
  const [next, setNext] = useState<{
    app: string;
    action: "connect" | "authorize";
  }>();
  function canLeaveEditor() {
    if (busy || sourceWorking) return false;
    if (
      knowledgeDirty &&
      !window.confirm("字段或指标尚未保存，确认放弃修改并离开吗？")
    )
      return false;
    if (draft && !window.confirm("放弃未保存的应用设置？")) return false;
    if (draft) setDraft(undefined);
    return true;
  }
  useAdministrationGuard(canLeaveEditor);
  useEffect(() => {
    if (!draft) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [draft]);
  function go(
    value: ApplicationView,
    app?: string,
    source?: string,
    selectedSection?: DictionarySection,
  ) {
    const href = applicationLink(value, {
      app,
      source,
      section: selectedSection,
    });
    if (href !== window.location.pathname + window.location.search) {
      window.history.pushState(null, "", href);
    }
  }
  const admin = user?.system_role === "admin";
  const query = useQuery({
    queryKey: ["system-applications", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<Application[]>("applications", "GET", undefined, signal),
    enabled: admin,
    retry: false,
  });

  const agents = useQuery({
    queryKey: ["application-agents", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<ManagedAgent[]>("agents", "GET", undefined, signal),
    enabled: admin,
    retry: false,
  });
  const list = query.data ?? [];
  const app =
    draft ?? (requestedApp ? list.find((x) => x.id === requestedApp) : list[0]);
  async function refresh() {
    await Promise.all(
      [
        "agents",
        "agent-assignments",
        "system-applications",
        "managed-agents",
        "application-agents",
        ORGANIZATION_QUERY_KEY,
      ].map((key) => client.invalidateQueries({ queryKey: [key] })),
    );
  }
  function open(item: Application) {
    if (!canLeaveEditor()) return;
    setEditingAgent("");
    setDraft(item.id ? undefined : item);
    go(item.id ? step : "overview", item.id);
    setWords(item.keywords.join("，"));
    setError("");
    setNext(undefined);
    setFiscalMonth("1");
    setFiscalEffective("");
  }
  async function save() {
    if (!draft || busy) return;
    setBusy(true);
    setError("");
    try {
      const { name, description, enabled, keywords, agents, revision } = draft;
      const original = list.find((item) => item.id === draft.id);
      if (draft.id && (original?.revision ?? -1) !== revision)
        throw new Error("应用已变化，请刷新后重新确认名单");
      const saved = await directoryApi<{ id: string }>(
        ...(draft.id
          ? ([`applications/${encodeURIComponent(draft.id)}`, "PUT"] as const)
          : (["applications", "POST"] as const)),
        {
          name,
          description,
          enabled,
          keywords,
          agents,
          selections: Object.fromEntries(
            Object.entries(draft.selections ?? {})
              .filter(([agent]) => Object.hasOwn(agents, agent))
              .flatMap(([agent, selection]) => {
                const delta = audienceDelta(
                  original?.selections?.[agent],
                  selection,
                );
                return Object.values(delta).some((ids) => ids.length)
                  ? [[agent, { delta }]]
                  : [];
              }),
          ),
          revision,
          delta: audienceDelta(original, draft),
          fiscal_calendars: draft.fiscal_calendars,
        },
      );
      await refresh();
      setDraft(undefined);
      go("overview", saved.id);
      setNext({ app: saved.id, action: draft.id ? "authorize" : "connect" });
      toast.success("系统应用已保存");
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }
  if (!admin) return null;
  return (
    <section className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">应用管理</h1>
          <p className="text-muted-foreground mt-1 text-sm">
            {app?.id
              ? app.name + " · " + applicationStepLabels[step]
              : "创建应用，或选择已有应用继续配置。"}
          </p>
        </div>
        {view === "overview" && (
          <Button disabled={busy} onClick={() => open(blank)}>
            <Plus size={15} />
            新增应用
          </Button>
        )}
      </header>
      {query.isLoading && <p>正在读取系统应用…</p>}
      {query.isError && (
        <p role="alert">应用加载失败，请检查管理权限并刷新。</p>
      )}
      <div className="flex flex-wrap gap-2">
        {list.map((item) => (
          <Button
            key={item.id}
            variant={app?.id === item.id ? "default" : "outline"}
            disabled={busy}
            onClick={() => open(item)}
          >
            {item.name}
            {item.enabled ? "" : " · 已停用"}
          </Button>
        ))}
      </div>
      {next && app?.id === next.app && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm"
        >
          应用已保存
          <Button variant="outline" size="sm" asChild>
            <Link
              href={
                next.action === "connect"
                  ? applicationLink("sources", { app: next.app })
                  : withAdminScope(ADMIN_PAGES.roles, { app: next.app })
              }
              onNavigate={(event) => {
                if (!canLeaveEditor()) event.preventDefault();
              }}
            >
              {next.action === "connect" ? "连接应用数据源" : "前往角色管理"}
            </Link>
          </Button>
        </div>
      )}
      {!app && !query.isLoading && !query.isError && (
        <p className="text-muted-foreground rounded-xl border border-dashed p-10 text-center">
          {requestedApp
            ? "链接指定的应用不可用，请重新选择应用。"
            : "请先创建人力、财务或运营等业务应用。"}
          {!requestedApp && view !== "overview" && (
            <Link href={ADMIN_PAGES.applications} className="ml-2 underline">
              前往应用管理
            </Link>
          )}
        </p>
      )}
      {app && (
        <div className="space-y-5">
          <ApplicationSteps
            app={app}
            active={step}
            busy={busy || sourceWorking}
            select={(nextStep) => {
              if (nextStep !== step && canLeaveEditor()) go(nextStep, app.id);
            }}
          />
          {step === "overview" && (
            <fieldset className="min-w-0 space-y-4" disabled={busy}>
              <section className="space-y-4 rounded-xl border p-4 text-sm">
                <h2 className="font-semibold">应用信息</h2>
                <label className="block">
                  应用名称
                  <Input
                    value={app.name}
                    maxLength={100}
                    onChange={(e) => setDraft({ ...app, name: e.target.value })}
                    placeholder="例如财务管理系统"
                  />
                </label>
                <label className="block">
                  应用说明
                  <Input
                    value={app.description}
                    maxLength={1000}
                    onChange={(e) =>
                      setDraft({ ...app, description: e.target.value })
                    }
                    placeholder="说明业务范围和主要数据来源"
                  />
                </label>
                <label className="block">
                  应用识别关键词
                  <Input
                    value={draft ? words : app.keywords.join("，")}
                    onChange={(e) => {
                      setWords(e.target.value);
                      setDraft({
                        ...app,
                        keywords: splitWords(e.target.value),
                      });
                    }}
                    placeholder="如财务、应收、利润"
                  />
                </label>
                <label className="block">
                  <input
                    type="checkbox"
                    checked={app.enabled}
                    onChange={(e) =>
                      setDraft({ ...app, enabled: e.target.checked })
                    }
                  />{" "}
                  启用应用
                </label>
                <p className="text-muted-foreground text-xs">
                  停用后，所属智能体将停止提供应用服务。成员和连接设置保留。
                </p>
              </section>
              <details className="space-y-3 rounded-xl border p-4 text-sm">
                <summary className="cursor-pointer font-semibold">
                  应用财历
                </summary>
                {(app.fiscal_calendars ?? []).map((calendar) => (
                  <p key={calendar.effective_month}>
                    {calendar.effective_month} 生效 · 财年从{" "}
                    {calendar.start_month} 月开始
                  </p>
                ))}
                <div className="flex flex-wrap items-end gap-2">
                  <label>
                    财年起始月
                    <Input
                      type="number"
                      min={1}
                      max={12}
                      value={fiscalMonth}
                      onChange={(e) => setFiscalMonth(e.target.value)}
                    />
                  </label>
                  <label>
                    生效年月
                    <Input
                      inputMode="numeric"
                      placeholder="202604"
                      value={fiscalEffective}
                      onChange={(e) => setFiscalEffective(e.target.value)}
                    />
                  </label>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={
                      !/^(19|20|21)\d{2}(0[1-9]|1[0-2])$/.test(
                        fiscalEffective,
                      ) ||
                      !/^([1-9]|1[0-2])$/.test(fiscalMonth) ||
                      Number(fiscalEffective) <=
                        ((app.fiscal_calendars ?? []).at(-1)?.effective_month ??
                          0)
                    }
                    onClick={() => {
                      setDraft({
                        ...app,
                        fiscal_calendars: [
                          ...(app.fiscal_calendars ?? []),
                          {
                            start_month: Number(fiscalMonth),
                            effective_month: Number(fiscalEffective),
                          },
                        ],
                      });
                      setFiscalEffective("");
                    }}
                  >
                    加入待发布财历
                  </Button>
                </div>
                <p className="text-muted-foreground">
                  保存应用后发布新财历版本。已发布版本按生效年月保留。
                </p>
              </details>
              {app.id ? (
                <>
                  <details className="space-y-3 rounded-xl border p-4" open>
                    <summary className="cursor-pointer text-sm font-semibold">
                      应用成员 · {app.user_ids.length} 个账号 /{" "}
                      {app.company_ids.length} 个部门
                    </summary>
                    <AudienceEditor
                      key={app.id}
                      value={app}
                      onChange={(v) =>
                        setDraft({
                          ...app,
                          user_ids: v.user_ids,
                          company_ids: v.company_ids ?? [],
                        })
                      }
                    />
                  </details>
                  <details className="space-y-3 rounded-xl border p-4 text-sm">
                    <summary className="cursor-pointer font-semibold">
                      所属智能体 · {Object.keys(app.agents).length} 个
                    </summary>
                    <p className="text-muted-foreground">
                      每个智能体只归属一个应用。指定模式沿用智能体的分配名单，应用外的账号不能使用。创建者也须加入应用。
                    </p>
                    {agents.isError && <p role="alert">无法加载智能体列表</p>}
                    {agents.data?.map((a) => {
                      const ownedBy = list.find(
                        (x) => x.id !== app.id && Object.hasOwn(x.agents, a.id),
                      );
                      const selected = Object.hasOwn(app.agents, a.id);
                      return (
                        <div
                          className="flex flex-wrap items-center gap-3 rounded-lg border p-3"
                          key={a.id}
                        >
                          <label className="flex min-w-0 flex-1 items-center gap-3">
                            <input
                              type="checkbox"
                              checked={selected}
                              disabled={!!ownedBy}
                              onChange={(e) => {
                                const map = { ...app.agents };
                                if (e.target.checked) map[a.id] = false;
                                else delete map[a.id];
                                setDraft({ ...app, agents: map });
                              }}
                            />
                            <span>
                              {a.display_name}
                              <small className="text-muted-foreground block break-all">
                                创建者 {a.owner}
                              </small>
                            </span>
                          </label>
                          {ownedBy && (
                            <span className="text-muted-foreground">
                              已归属 {ownedBy.name}
                            </span>
                          )}
                          {selected && (
                            <select
                              className="bg-background rounded-md border p-2"
                              aria-label={a.display_name + "使用方式"}
                              value={app.agents[a.id] ? "all" : "limited"}
                              onChange={(e) =>
                                setDraft({
                                  ...app,
                                  agents: {
                                    ...app.agents,
                                    [a.id]: e.target.value === "all",
                                  },
                                })
                              }
                            >
                              <option value="limited">指定账号／部门</option>
                              <option value="all">应用全员</option>
                            </select>
                          )}
                          {selected && !app.agents[a.id] && (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() =>
                                setEditingAgent(
                                  editingAgent === a.id ? "" : a.id,
                                )
                              }
                            >
                              {editingAgent === a.id ? "收起名单" : "指定名单"}
                            </Button>
                          )}
                          {selected &&
                            !app.agents[a.id] &&
                            editingAgent === a.id && (
                              <div className="w-full space-y-2 border-t pt-3">
                                {!app.selections?.[a.id] && (
                                  <p className="text-muted-foreground text-xs">
                                    首次纳入应用时保留原名单，勾选的账号和部门将追加到名单。
                                  </p>
                                )}
                                <AudienceEditor
                                  key={a.id}
                                  exclude={a.owner}
                                  value={
                                    app.selections?.[a.id] ?? {
                                      user_ids: [],
                                      company_ids: [],
                                    }
                                  }
                                  onChange={(v) =>
                                    setDraft({
                                      ...app,
                                      selections: {
                                        ...app.selections,
                                        [a.id]: {
                                          user_ids: v.user_ids,
                                          company_ids: v.company_ids ?? [],
                                        },
                                      },
                                    })
                                  }
                                />
                              </div>
                            )}
                        </div>
                      );
                    })}
                  </details>
                  <section className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4 text-sm">
                    <div>
                      <h2 className="font-semibold">业务角色与字段授权</h2>
                      <p className="text-muted-foreground">
                        发布指标后，为试点成员核对本应用的角色、字段和用途。
                      </p>
                    </div>
                    <Button size="sm" variant="outline" asChild>
                      <Link
                        href={withAdminScope(ADMIN_PAGES.roles, {
                          app: app.id,
                        })}
                        onNavigate={(event) => {
                          if (!canLeaveEditor()) event.preventDefault();
                        }}
                      >
                        查看本应用角色
                      </Link>
                    </Button>
                  </section>
                </>
              ) : (
                <p className="text-muted-foreground text-sm">
                  保存应用后可指定成员和智能体。
                </p>
              )}
            </fieldset>
          )}
          {step !== "overview" && app.id && (
            <Sources
              onDirtyChange={setKnowledgeDirty}
              onWorkingChange={setSourceWorking}
              key={app.id}
              app={app}
              refresh={refresh}
              tab={view === "overview" ? "sources" : view}
              requestedSource={source}
              requestedMetric={metric}
              requestedSection={section}
              onSourceChange={(id, nextSection) =>
                go("knowledge", app.id, id, nextSection)
              }
            />
          )}
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          )}
          {draft && (
            <div className="bg-background sticky bottom-0 flex items-center justify-end gap-3 border-t py-3">
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => {
                  setDraft(undefined);
                  setError("");
                }}
              >
                取消
              </Button>
              <Button
                disabled={busy || !app.name.trim()}
                onClick={() => void save()}
              >
                {busy ? "正在保存…" : "保存应用"}
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
