"use client";

import { ArrowLeft, BellRing, Layers3, Plus, RefreshCw } from "lucide-react";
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
  type Published,
  type Trial,
  type Workspace,
  type Draft,
} from "./api";
import { Builder } from "./builder";
import { CatalogStart } from "./catalog-start";
import { CopyDraft } from "./copy-draft";
import { field, panel } from "./fields";
import { HandoffPanel, type Preview, type Transfer } from "./handoff";
import { Parallel } from "./parallel";
import { Registry } from "./registry";
import { Reviews } from "./reviews";
import { SkillFinder, type Home, type Target } from "./skill-finder";
import { SubscribeSkillDialog } from "./subscribe-dialog";
import { BlueprintTemplates } from "./templates";
import { TrialPanel } from "./trial";

const errorText = (cause: unknown) =>
  cause instanceof Error ? cause.message : "加载失败，请重试。";
const hasAssets = (data: Workspace) =>
  data.assets.some((a) => a.enabled !== false && !a.stale);

export function Studio({
  administration = false,
}: { administration?: boolean } = {}) {
  const [apps, setApps] = useState<Entry[] | null>(null);
  const [admin, setAdmin] = useState(false);
  const [app, setApp] = useState("");
  const [home, setHome] = useState<Home>();
  const [target, setTarget] = useState<Target>();
  const [query, setQuery] = useState("");
  const [unavailable, setUnavailable] = useState(false);
  const [transfer, setTransfer] = useState<Transfer>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [scope, setScope] = useState({ source: "", metric: "" });
  useEffect(() => {
    let active = true;
    const params = new URLSearchParams(window.location.search);
    const token = params.get("handoff");
    const scoped =
      token !== null ||
      params.has("app") ||
      params.has("agent") ||
      params.has("skill");
    void api<{ admin: boolean; apps: Entry[]; home?: Home }>(
      scoped ? "" : "?home=1",
    )
      .then(async (result) => {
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
          // 多应用不以目录顺序替用户选择业务范围。失效链接也不能回退到其他应用。
          const activeApp =
            requested != null
              ? result.apps.find((v) => v.id === requested)
              : !scoped && result.apps.length === 1
                ? result.apps.at(0)
                : undefined;
          setUnavailable(scoped && !activeApp);
          setHome(result.home);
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
  function openApp(id: string, next?: Target) {
    setTarget(next);
    setUnavailable(false);
    setTransfer(undefined);
    setHome(undefined);
    if (!next) setQuery("");
    setScope({ source: "", metric: "" });
    window.history.replaceState(
      null,
      "",
      withAdminScope(window.location.pathname, { app: id }),
    );
    setApp(id);
    if (!id) {
      setApps(null);
      setRefresh((n) => n + 1);
    }
  }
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
                先找可用的技能，选择后核对期间和范围。每次执行都会重新检查权限。
              </p>
            </div>
          </div>
          {apps?.length ? (
            <label className="flex items-center gap-3 text-sm whitespace-nowrap">
              按应用浏览
              <select
                value={app}
                onChange={(event) => openApp(event.target.value)}
                className={field + " min-w-44"}
              >
                {(apps.length > 1 || !app) && (
                  <option value="">
                    {unavailable ? "请选择应用" : "全部可用应用"}
                  </option>
                )}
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
        ) : !app && apps.length && !unavailable && home ? (
          <>
            {admin && !home.skills.length && (
              <p className={panel}>
                请先在「按应用浏览」中选择应用，核对数据源和可登记指标。
              </p>
            )}
            <SkillFinder
              home={home}
              apps={apps}
              query={query}
              onQuery={setQuery}
              onOpen={openApp}
            />
          </>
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
            app={app}
            target={target}
            initialQuery={query}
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
  app,
  target,
  initialQuery,
  root,
  transfer,
  admin,
  administration,
}: {
  app: string;
  target?: Target;
  initialQuery: string;
  root: `/${string}`;
  transfer: Transfer | undefined;
  admin: boolean;
  administration: boolean;
}) {
  const [data, setData] = useState<Workspace>();
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const [tab, setTab] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    if (
      target ||
      transfer ||
      !admin ||
      "/" + encodeURIComponent(params.get("app") ?? "") !== root
    )
      return "执行技能";
    if (params.get("tab") === "reviews") return "审批与版本";
    return params.has("source") || administration ? "资产管理" : "执行技能";
  });
  const [busy, setBusy] = useState(false);
  const [editor, setEditor] = useState(0);
  const [draft, setDraft] = useState<Draft>();
  const [editing, setEditing] = useState(false);
  const [request, setRequest] = useState("");
  const [query, setQuery] = useState(initialQuery);
  const [selected, setSelected] = useState(() => {
    if (transfer) return transfer.agent + "/" + transfer.skill;
    if (target?.kind === "skill")
      return target.skill.agent_id + "/" + target.skill.id;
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
        if (!live) return;
        setData(r);
        if (target?.kind === "draft" || target?.kind === "create") {
          const item =
            target.kind === "draft"
              ? r.drafts.find(
                  (d) =>
                    d.id === target.draft.id &&
                    d.revision === target.draft.revision,
                )
              : undefined;
          if (
            !r.actions.includes("author") ||
            (target.kind === "draft" && !item)
          ) {
            setError("草稿已变更或编写权限已变化，请核对当前可用内容。");
            return;
          }
          if (target.kind === "create" && !hasAssets(r)) {
            setError("当前没有可用指标，需求已保留。请先核对指标登记和授权。");
            return;
          }
          setDraft(item);
          setRequest(target.kind === "create" ? target.request : "");
          setEditing(true);
          setTab("我的草稿");
        }
        if (
          target?.kind === "skill" &&
          !r.published.some(
            (p) =>
              p.agent_id === target.skill.agent_id &&
              p.id === target.skill.id &&
              p.revision === target.skill.revision,
          )
        ) {
          setSelected("");
          setError("所选技能已变更或不可用，请重新选择。");
        }
      })
      .catch((cause: unknown) => {
        if (live) setError(errorText(cause));
      });
    return () => {
      live = false;
    };
  }, [root, target, attempt]);
  if (!data)
    return error ? (
      <p role="alert">
        {error}{" "}
        <Button
          onClick={() => {
            setError("");
            setAttempt((n) => n + 1);
          }}
        >
          重试
        </Button>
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
  const choices = data.published.filter(
    (p) => p.app_id == null || p.app_id === app,
  );
  const choice = choices.find((p) => p.agent_id + "/" + p.id === selected);
  const ready = hasAssets(data);
  const edit = (item?: Draft, text = "") => {
    setRequest(text);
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
        {author &&
          ready &&
          !editing &&
          (!query.trim() || tab === "我的草稿") && (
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
      {tab === "执行技能" && (
        <>
          {choice ? (
            <Execution
              key={JSON.stringify([
                choice.agent_id,
                choice.id,
                choice.revision,
              ])}
              context={context}
              admin={admin}
              choice={choice}
              transfer={transfer}
              onBack={() => setSelected("")}
              onEdit={author && !editing ? edit : undefined}
            />
          ) : (
            <>
              {selected && (
                <p role="status">
                  链接指定的技能不可用，请选择当前可执行的技能。
                </p>
              )}
              {!ready && admin && !choices.length && (
                <CatalogStart app={app} onRegistry={() => setTab("资产管理")} />
              )}
              {!ready && author && !admin && !choices.length && (
                <p className={panel}>
                  当前没有可用于建稿的指标，请联系应用管理员登记指标并核对授权。
                </p>
              )}
              <SkillFinder
                apps={[{ id: app, name: "" }]}
                home={{
                  skills: choices.map((p) => ({ ...p, app_id: app })),
                  drafts: author
                    ? data.drafts.map((d) => ({
                        app_id: app,
                        id: d.id,
                        title: d.body.title,
                        revision: d.revision,
                      }))
                    : [],
                  author_apps: author && ready ? [app] : [],
                }}
                query={query}
                onQuery={setQuery}
                busy={busy}
                resumeEditing={
                  author && editing ? () => setTab("我的草稿") : undefined
                }
                onOpen={(_, next) => {
                  if (next.kind === "skill")
                    setSelected(next.skill.agent_id + "/" + next.skill.id);
                  else if (next.kind === "create")
                    edit(undefined, next.request);
                  else edit(data.drafts.find((d) => d.id === next.draft.id));
                }}
              />
            </>
          )}
          <Parallel />
        </>
      )}
      {author && (
        <div hidden={tab !== "我的草稿"}>
          {editing ? (
            <Builder
              key={editor}
              context={context}
              initial={draft}
              initialRequest={request}
              onClose={() => setEditing(false)}
            />
          ) : (
            <div className="space-y-4">
              {ready && <BlueprintTemplates context={context} onSaved={edit} />}
              <section className={panel}>
                <h2 className="font-semibold">我的草稿</h2>
                {!data.drafts.length && (
                  <p className="text-muted-foreground text-sm">
                    {ready
                      ? "可从上方模板创建草稿，也可新建空白技能。"
                      : "请先登记指标或联系应用管理员核对授权。"}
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
        <Reviews
          context={context}
          canOpenRouting={admin}
          onEdit={author && !editing ? edit : undefined}
        />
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

// 执行与订阅共用当前查询条件。技能、绑定或修订变化时整块卸载，包括未确认的订阅。
function Execution({
  context,
  admin,
  choice,
  transfer,
  onEdit,
  onBack,
}: {
  context: Context;
  admin: boolean;
  choice: Published;
  transfer?: Transfer;
  onEdit?: (draft: Draft) => void;
  onBack: () => void;
}) {
  const { root, busy, run, data } = context;
  const [trial, setTrial] = useState<Trial>();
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

  return (
    <section className={panel}>
      <Button variant="ghost" size="sm" onClick={onBack}>
        <ArrowLeft />
        返回找技能
      </Button>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="font-semibold">{choice.title}</h2>
          <p className="text-muted-foreground text-sm">
            {choice.agent_name} · V{choice.revision}
          </p>
          <p className="text-muted-foreground text-sm">{choice.purpose}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={busy || !trial}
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
                  await api<NonNullable<typeof insights>>(`${root}/insights`),
                );
              })
            }
          >
            {insights ? "刷新运行洞察" : "近 30 天运行洞察"}
          </Button>
          {onEdit && choice.charts?.length > 0 && (
            <CopyDraft context={context} published={choice} onSaved={onEdit} />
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
                {admin ? "本技能" : "本人使用本技能"}近 {insights.days} 天执行：
                <strong>{stat?.runs ?? 0}</strong> 次
              </span>
              {admin && (
                <span>
                  覆盖用户：<strong>{stat?.unique_users ?? 0}</strong> 人
                </span>
              )}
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
                {admin ? "应用总计" : "本人当前可用技能合计"}：
                {insights.total_runs} 次执行
                {admin && <> · {insights.active_users} 人活跃</>}
              </span>
            </div>
          );
        })()}
      {transfer &&
      transfer.agent === choice.agent_id &&
      transfer.skill === choice.id ? (
        <HandoffPanel
          onTrialChange={setTrial}
          context={context}
          published={choice}
          transfer={transfer}
        />
      ) : (
        <TrialPanel
          onTrialChange={setTrial}
          context={context}
          published={choice}
          steps={choice.charts ?? []}
        />
      )}
      <SubscribeSkillDialog
        trial={trial}
        companies={data.companies}
        skill={choice}
        open={subscribeOpen}
        onOpenChange={setSubscribeOpen}
      />
    </section>
  );
}
