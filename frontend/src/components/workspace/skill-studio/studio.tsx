"use client";

import {
  ArrowLeft,
  BellRing,
  BookOpenCheck,
  Layers3,
  Plus,
  RefreshCw,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  applicationLink,
  withAdminScope,
} from "@/core/organization/admin-links";

import {
  api,
  type Context,
  type Entry,
  type Workspace,
  type Draft,
} from "./api";
import { Builder } from "./builder";
import { field, panel } from "./fields";
import { HandoffPanel, type Preview, type Transfer } from "./handoff";
import { Parallel } from "./parallel";
import { Registry } from "./registry";
import { Reviews } from "./reviews";
import { SubscribeSkillDialog } from "./subscribe-dialog";
import { BlueprintTemplates } from "./templates";
import { TrialPanel } from "./trial";

const errorText = (cause: unknown) =>
  cause instanceof Error ? cause.message : "加载失败，请重试。";
export function Studio({
  administration = false,
}: { administration?: boolean } = {}) {
  const [apps, setApps] = useState<Entry[] | null>(null);
  const [admin, setAdmin] = useState(false);
  const [app, setApp] = useState("");
  const [transfer, setTransfer] = useState<Transfer>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [scope, setScope] = useState({ source: "", metric: "" });
  useEffect(() => {
    let active = true;
    void api<{ admin: boolean; apps: Entry[] }>("")
      .then(async (result) => {
        const params = new URLSearchParams(window.location.search);
        const token = params.get("handoff");
        const restored =
          active && token !== null
            ? { ...(await api<Preview>("/handoff", { token })), token }
            : undefined;
        if (active) {
          setAdmin(result.admin);
          setApps(result.apps);
          setTransfer(restored);
          const requested = restored?.app ?? params.get("app");
          setScope({
            source: params.get("source") ?? "",
            metric: params.get("metric") ?? "",
          });
          const activeApp = requested
            ? result.apps.find((v) => v.id === requested)
            : result.apps[0];
          setApp(activeApp?.id ?? "");
          setError("");
        }
      })
      .catch((e: unknown) => {
        if (active) setError(errorText(e));
      });
    return () => {
      active = false;
    };
  }, [refresh]);
  return (
    <div className="bg-muted/25 h-full min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1500px] space-y-5 px-4 py-6 sm:px-8">
        <Link
          href={
            administration && app
              ? applicationLink(scope.metric ? "metrics" : "sources", {
                  app,
                  ...scope,
                })
              : administration
                ? ADMIN_PAGES.applications
                : "/workspace/capabilities?tab=skills"
          }
          className="text-muted-foreground inline-flex items-center gap-2 text-sm hover:underline"
        >
          <ArrowLeft size={15} />
          {administration
            ? scope.metric
              ? "返回指标中心"
              : "返回应用数据"
            : "能力中心"}
        </Link>
        <header className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <span className="rounded-xl bg-teal-600/10 p-3 text-teal-700 dark:text-teal-300">
              <Layers3 size={26} />
            </span>
            <div>
              <h1 className="text-2xl font-semibold tracking-tight">
                业务技能工坊
              </h1>
              <p className="text-muted-foreground mt-1 text-sm">
                选择应用，使用经过审核的指标和制度。每次执行都按你的实时权限取数。
              </p>
            </div>
          </div>
          {apps?.length ? (
            <label className="flex items-center gap-3 text-sm whitespace-nowrap">
              当前应用
              <select
                value={app}
                onChange={(event) => {
                  const id = event.target.value;
                  setTransfer(undefined);
                  setApp(id);
                  setScope({ source: "", metric: "" });
                  window.history.replaceState(
                    null,
                    "",
                    withAdminScope(window.location.pathname, { app: id }),
                  );
                }}
                className={field + " min-w-44"}
              >
                {!app && <option value="">请选择应用</option>}
                {apps.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
        </header>
        {error ? (
          <p role="alert">
            {error}{" "}
            <Button variant="outline" onClick={() => setRefresh((r) => r + 1)}>
              重试
            </Button>
          </p>
        ) : !apps ? (
          <p>正在加载应用…</p>
        ) : !app ? (
          <p className={panel}>
            {apps.length
              ? "链接指定的应用不可用，请在上方重新选择。"
              : "暂无可访问应用，请联系管理员。"}
          </p>
        ) : (
          <Desk
            key={transfer?.token ?? app}
            transfer={transfer}
            root={`/${encodeURIComponent(app)}`}
            admin={admin}
            administration={administration}
          />
        )}
      </div>
    </div>
  );
}

function Desk({
  root,
  transfer,
  admin,
  administration,
}: {
  root: `/${string}`;
  transfer: Transfer | undefined;
  admin: boolean;
  administration: boolean;
}) {
  const [data, setData] = useState<Workspace>();
  const [error, setError] = useState("");
  const [tab, setTab] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    if (!admin || "/" + encodeURIComponent(params.get("app") ?? "") !== root)
      return "执行技能";
    if (params.get("tab") === "reviews") return "审批与版本";
    return params.has("source") || administration ? "资产管理" : "执行技能";
  });
  const [busy, setBusy] = useState(false);
  const [editor, setEditor] = useState(0);
  const [draft, setDraft] = useState<Draft>();
  const [editing, setEditing] = useState(false);
  const [subscribeOpen, setSubscribeOpen] = useState(false);
  const [insights, setInsights] = useState<{
    days: number;
    total_runs: number;
    total_downloads: number;
    active_users: number;
    skills: Record<
      string,
      {
        runs: number;
        downloads: number;
        unique_users: number;
        last_run_at: string | null;
      }
    >;
  }>();
  const [selected, setSelected] = useState(() => {
    if (transfer) return transfer.agent + "/" + transfer.skill;
    const params = new URLSearchParams(window.location.search);
    const agent = params.get("agent");
    const skill = params.get("skill");
    return agent &&
      skill &&
      "/" + encodeURIComponent(params.get("app") ?? "") === root
      ? agent + "/" + skill
      : "";
  });
  const reload = async () => {
    setData(await api<Workspace>(root));
  };
  const run: Context["run"] = async (work) => {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    let live = true;
    void api<Workspace>(root)
      .then((r) => {
        if (live) setData(r);
      })
      .catch((cause: unknown) => {
        if (live) setError(errorText(cause));
      });
    return () => {
      live = false;
    };
  }, [root]);
  if (!data)
    return error ? (
      <p role="alert">
        {error} <Button onClick={() => void run(reload)}>重试</Button>
      </p>
    ) : (
      <p>正在核对应用范围…</p>
    );
  const context = { root, data, run, reload, busy };
  const author = data.actions.includes("author");
  const tabs = [
    "执行技能",
    ...(author ? ["我的草稿"] : []),
    ...(data.actions.length ? ["审批与版本"] : []),
    ...(admin ? ["资产管理"] : []),
  ];
  const choice = selected
    ? data.published.find((p) => p.agent_id + "/" + p.id === selected)
    : data.published[0];
  const edit = (item?: Draft) => {
    setEditor((i) => i + 1);
    setDraft(item);
    setEditing(true);
    setTab("我的草稿");
    setError("");
  };
  return (
    <>
      <div className="flex flex-wrap items-center gap-3 border-b">
        <nav
          aria-label="工坊功能"
          className="flex flex-1 gap-5 overflow-x-auto"
        >
          {tabs.map((name) => (
            <button
              key={name}
              type="button"
              aria-current={tab === name ? "page" : undefined}
              className={
                "border-b-2 py-4 text-sm whitespace-nowrap " +
                (tab === name
                  ? "border-teal-600 font-semibold text-teal-700 dark:text-teal-300"
                  : "text-muted-foreground border-transparent")
              }
              onClick={() => {
                setTab(name);
                setError("");
              }}
            >
              {name}
            </button>
          ))}
        </nav>
        <Button
          size="sm"
          variant="ghost"
          disabled={busy}
          onClick={() => void run(reload)}
        >
          <RefreshCw size={15} />
          刷新
        </Button>
        {author && (
          <Button size="sm" disabled={busy} onClick={() => edit()}>
            <Plus />
            新建技能
          </Button>
        )}
      </div>
      {error && (
        <div
          className="bg-destructive/10 text-destructive sticky top-0 z-10 rounded-lg p-3 text-sm"
          role="alert"
        >
          {error}
        </div>
      )}
      {busy && (
        <p role="status" className="text-muted-foreground text-sm">
          正在核验并处理，请稍候…
        </p>
      )}
      {tab === "执行技能" && <Parallel />}
      {tab === "执行技能" &&
        (data.published.length ? (
          <div className="grid items-start gap-4 lg:grid-cols-[300px_minmax(0,1fr)]">
            <section className={panel}>
              <h2 className="font-semibold">
                可执行技能 · {data.published.length}
              </h2>
              {data.published.map((p) => (
                <button
                  type="button"
                  key={p.agent_id + p.id}
                  onClick={() => setSelected(p.agent_id + "/" + p.id)}
                  className={
                    "w-full rounded-lg border p-3 text-left text-sm " +
                    (p === choice ? "border-teal-600 bg-teal-600/5" : "")
                  }
                >
                  <b>{p.title}</b>
                  <span className="text-muted-foreground mt-1 block">
                    {p.agent_name} · V{p.revision} ·{" "}
                    {p.auto_ready === false && p.automatic
                      ? "可手选 · 自动匹配的全局条件未满足"
                      : p.automatic
                        ? "自动 / 手选"
                        : "手选"}
                  </span>
                </button>
              ))}
            </section>
            {choice ? (
              <section className={panel}>
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h2 className="font-semibold">{choice.title}</h2>
                    <p className="text-muted-foreground text-sm">
                      {choice.purpose}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => setSubscribeOpen(true)}
                    >
                      <BellRing size={14} />
                      定时订阅推送
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() =>
                        void run(async () => {
                          setInsights(
                            await api<NonNullable<typeof insights>>(
                              `${root}/insights`,
                            ),
                          );
                        })
                      }
                    >
                      {insights ? "刷新运行洞察" : "近 30 天运行洞察"}
                    </Button>
                    {author && choice.charts?.length > 0 && (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            const cloned = await api<Draft>(`${root}/drafts`, {
                              revision: 0,
                              body: {
                                title: (choice.title + "（副本）").slice(0, 80),
                                purpose: choice.purpose,
                                steps: choice.charts,
                                rules: [],
                                questions: [],
                                references: [],
                                cases: [],
                              },
                            });
                            await reload();
                            edit(cloned);
                          })
                        }
                      >
                        复制为我的草稿
                      </Button>
                    )}
                  </div>
                </div>
                {insights &&
                  (() => {
                    const stat = insights.skills[choice.id];
                    return (
                      <div
                        role="status"
                        className="bg-muted/40 flex flex-wrap gap-4 rounded-lg px-3 py-2 text-xs"
                      >
                        <span>
                          本技能近 {insights.days} 天执行：
                          <strong>{stat?.runs ?? 0}</strong> 次
                        </span>
                        <span>
                          覆盖用户：<strong>{stat?.unique_users ?? 0}</strong>{" "}
                          人
                        </span>
                        <span>
                          报告导出：<strong>{stat?.downloads ?? 0}</strong> 次
                        </span>
                        <span>
                          最近运行：
                          {stat?.last_run_at
                            ? new Date(stat.last_run_at).toLocaleString("zh-CN")
                            : "暂无记录"}
                        </span>
                        <span className="text-muted-foreground ml-auto">
                          应用总计：{insights.total_runs} 次执行 ·{" "}
                          {insights.active_users} 人活跃
                        </span>
                      </div>
                    );
                  })()}
                {transfer &&
                transfer.agent === choice.agent_id &&
                transfer.skill === choice.id ? (
                  <HandoffPanel
                    key={transfer.token + choice.revision}
                    context={context}
                    published={choice}
                    transfer={transfer}
                  />
                ) : (
                  <TrialPanel
                    key={choice.agent_id + choice.id + choice.revision}
                    context={context}
                    published={choice}
                    steps={choice.charts ?? []}
                  />
                )}
                <SubscribeSkillDialog
                  key={choice.agent_id + "/" + choice.id}
                  skill={choice}
                  open={subscribeOpen}
                  onOpenChange={setSubscribeOpen}
                />
              </section>
            ) : (
              <section className={panel}>
                <p role="status">
                  链接指定的技能不可用，请选择当前可执行的技能。
                </p>
              </section>
            )}
          </div>
        ) : (
          <section className={panel + " py-16 text-center"}>
            <BookOpenCheck
              className="text-muted-foreground mx-auto"
              size={30}
            />
            <h2 className="font-semibold">当前没有可执行的已发布技能</h2>
            <p className="text-muted-foreground text-sm">
              管理员发布技能后，你还需要对应的智能体和指标权限。
            </p>
          </section>
        ))}
      {author && (
        <div hidden={tab !== "我的草稿"}>
          {editing ? (
            <Builder
              key={editor}
              context={context}
              initial={draft}
              onClose={() => setEditing(false)}
            />
          ) : (
            <div className="space-y-4">
              <BlueprintTemplates context={context} onSaved={edit} />
              <section className={panel}>
                <h2 className="font-semibold">我的草稿</h2>
                {!data.drafts.length && (
                  <p className="text-muted-foreground text-sm">
                    可从上方模板创建草稿，也可新建空白技能。
                  </p>
                )}
                {data.drafts.map((d) => (
                  <button
                    key={d.id}
                    type="button"
                    onClick={() => edit(d)}
                    className="hover:bg-muted flex w-full justify-between rounded-lg border p-4 text-sm"
                  >
                    <b>{d.body.title}</b>
                    <span>修订 {d.revision} · 编辑</span>
                  </button>
                ))}
              </section>
            </div>
          )}
        </div>
      )}
      {tab === "审批与版本" && (
        <Reviews context={context} canOpenRouting={admin} />
      )}
      {tab === "资产管理" && admin && (
        <Registry
          context={context}
          openDraft={edit}
          openReviews={() => setTab("审批与版本")}
        />
      )}
    </>
  );
}
