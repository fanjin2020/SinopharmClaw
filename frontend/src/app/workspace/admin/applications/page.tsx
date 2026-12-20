"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Database, Plus, UsersRound } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sources } from "@/components/workspace/administration/applications/sources";
import { AudienceEditor } from "@/components/workspace/administration/audience-editor";
import { PageTabs } from "@/components/workspace/administration/page-tabs";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { ORGANIZATION_QUERY_KEY } from "@/core/organization/api";
import {
  splitWords,
  type Application,
  type ManagedAgent,
} from "@/core/organization/applications";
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
  const [id, choose] = useState<string>();
  const [editingAgent, setEditingAgent] = useState("");
  const [draft, setDraft] = useState<Application>();
  const { t } = useI18n();
  const nav = t.administration.navigation;
  const sections = [
    ["basic", nav.basic],
    ["members", nav.members],
    ["agents", nav.assignedAgents],
    ["sources", nav.sources],
    ["knowledge", nav.knowledge],
    ["metrics", nav.metrics],
    ["joint", nav.joint],
    ["quality", nav.quality],
  ] as const;
  const [tab, select] = useState<(typeof sections)[number][0]>("sources");
  // 分组只改变导航。每个功能沿用原来的组件和权限，草稿保存规则保持一致。
  type Section = (typeof sections)[number][0];
  const groups = [
    ["sources", nav.sources],
    ["knowledge", "业务字典与指标"],
    ["agents", "技能与使用范围"],
    ["quality", "学习与质量"],
  ] as const;
  const sectionsByGroup: Record<(typeof groups)[number][0], Section[]> = {
    sources: ["sources"],
    knowledge: ["knowledge", "metrics", "joint"],
    agents: ["basic", "members", "agents"],
    quality: ["quality"],
  };
  const group =
    groups.find(([key]) => sectionsByGroup[key].includes(tab))?.[0] ??
    "sources";
  const children = sections.filter(([key]) =>
    sectionsByGroup[group].includes(key),
  );
  function selectSection(key: Section) {
    if (key !== tab && !canLeaveEditor()) return;
    select(key);
    if (key === "basic") setWords(app?.keywords.join("，") ?? "");
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [words, setWords] = useState("");
  const [knowledgeDirty, setKnowledgeDirty] = useState(false);
  function canLeaveEditor() {
    return (
      !knowledgeDirty ||
      window.confirm("字段或指标尚未保存，确认放弃修改并离开吗？")
    );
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
  const app = draft ?? list.find((x) => x.id === id) ?? list[0];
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
    if (draft && !window.confirm("放弃未保存的应用设置？")) return;
    setEditingAgent("");
    choose(item.id);
    setDraft(item.id ? undefined : item);
    select(item.id ? "sources" : "basic");
    setWords(item.keywords.join("，"));
    setError("");
  }
  async function save() {
    if (!draft || busy) return;
    setBusy(true);
    setError("");
    try {
      const {
        name,
        description,
        enabled,
        keywords,
        agents,
        revision,
        user_ids,
        company_ids,
      } = draft;
      const saved = await directoryApi<{ id: string }>(
        "applications" + (draft.id ? "/" + draft.id : ""),
        draft.id ? "PUT" : "POST",
        {
          name,
          description,
          enabled,
          keywords,
          agents,
          selections: Object.fromEntries(
            Object.entries(draft.selections ?? {}).filter(([agent]) =>
              Object.hasOwn(agents, agent),
            ),
          ),
          revision,
          user_ids,
          company_ids,
        },
      );
      await refresh();
      setDraft(undefined);
      choose(saved.id);
      toast.success("系统应用已保存");
      if (!draft.id) select("members");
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
          <h1 className="text-xl font-semibold">系统应用管理</h1>
          <p className="text-muted-foreground mt-1 text-sm">
            配置应用、成员、智能体和数据源。在角色管理中授权业务数据，再到用户管理为账号分配应用与角色。
          </p>
        </div>
        <Button asChild variant="outline" className="ml-auto">
          <Link
            onClick={(event) => {
              if (
                !canLeaveEditor() ||
                (draft && !window.confirm("放弃未保存的应用设置？"))
              )
                event.preventDefault();
            }}
            href={
              "/workspace/capabilities/studio" +
              (app?.id ? "?app=" + encodeURIComponent(app.id) : "")
            }
          >
            业务技能工坊
          </Link>
        </Button>
        <Button disabled={busy} onClick={() => open(blank)}>
          <Plus size={15} />
          新增应用
        </Button>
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
      {!app && !query.isLoading && !query.isError && (
        <p className="text-muted-foreground rounded-xl border border-dashed p-10 text-center">
          请先创建人力、财务或运营等业务应用。
        </p>
      )}
      {app && (
        <div className="space-y-5">
          <div className="grid gap-3 sm:grid-cols-3">
            {[
              {
                icon: UsersRound,
                title: "成员范围",
                value:
                  app.user_ids.length +
                  " 账号 / " +
                  app.company_ids.length +
                  " 部门",
              },
              {
                icon: Bot,
                title: "所属智能体",
                value: Object.keys(app.agents).length + " 个",
              },
              {
                icon: Database,
                title: "数据来源",
                value: app.sources.length + " 个",
              },
            ].map(({ icon: Icon, title, value }) => (
              <div className="rounded-xl border p-3" key={title}>
                <div className="text-muted-foreground flex items-center gap-2 text-xs">
                  <Icon size={15} />
                  {title}
                </div>
                <div className="mt-2 text-sm font-semibold sm:text-base">
                  {value}
                </div>
              </div>
            ))}
          </div>
          <div className="space-y-2">
            <PageTabs
              label={nav.applications}
              tabs={groups}
              active={group}
              disabled={(key) =>
                busy || ((!app.id || !!draft) && key !== "agents")
              }
              select={(key) => {
                if (key !== group) selectSection(key);
              }}
            />
            {children.length > 1 && (
              <PageTabs
                label="应用子功能"
                tabs={children}
                active={tab}
                select={selectSection}
                disabled={() => busy}
              />
            )}
            {group === "sources" && (
              <p className="text-muted-foreground text-sm">
                {!app.id || !app.sources.length
                  ? "先添加数据库或接口，完成访问授权后验证连接。"
                  : app.sources.some(
                        (s) =>
                          s.enabled && s.kind === "database" && !s.has_draft,
                      )
                    ? "有连接尚未准备字典。浏览并选表后点“保存并准备字典”。"
                    : app.sources.some((s) => s.has_draft && !s.published)
                      ? "有字典待审核。点“维护数据”，核对公司范围、业务字段和指标后发布。"
                      : "来源已配置。发布指标后可点“用于业务技能”登记到工坊。"}
              </p>
            )}
          </div>
          {tab === "basic" && (
            <div className="space-y-4 rounded-xl border p-4 text-sm">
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
                    setDraft({ ...app, keywords: splitWords(e.target.value) });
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
            </div>
          )}
          {tab === "members" && (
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
          )}
          {tab === "agents" && (
            <div className="space-y-2 text-sm">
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
                          setEditingAgent(editingAgent === a.id ? "" : a.id)
                        }
                      >
                        {editingAgent === a.id ? "收起名单" : "指定名单"}
                      </Button>
                    )}
                    {selected && !app.agents[a.id] && editingAgent === a.id && (
                      <div className="w-full space-y-2 border-t pt-3">
                        {!app.selections?.[a.id] && (
                          <p className="text-muted-foreground text-xs">
                            首次纳入应用时，留空沿用智能体现有名单。勾选后会替换原名单。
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
            </div>
          )}
          {(tab === "sources" ||
            tab === "knowledge" ||
            tab === "metrics" ||
            tab === "joint" ||
            tab === "quality") && (
            <Sources
              onDirtyChange={setKnowledgeDirty}
              key={app.id + "/" + tab}
              app={app}
              refresh={refresh}
              tab={tab}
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
                  select("sources");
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
