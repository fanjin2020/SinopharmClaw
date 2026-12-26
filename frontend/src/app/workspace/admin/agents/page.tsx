"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Plus, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AdministrationHeading } from "@/components/workspace/administration/administration-heading";
import {
  ManagedAgentDialog,
  type AgentAction,
} from "@/components/workspace/administration/managed-agent-dialog";
import {
  ManagedAgentTree,
  type AgentChoice,
  type AgentEntry,
} from "@/components/workspace/administration/managed-agent-tree";
import { TreeLayout } from "@/components/workspace/administration/tree-layout";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { withAdminScope } from "@/core/organization/admin-links";
import type { Application } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

export default function ManagedAgents() {
  const { user } = useAuth();
  const client = useQueryClient();
  const admin = user?.system_role === "admin";
  const [action, setAction] = useState<AgentAction>();
  const [q, setQ] = useState("");
  const [choice, choose] = useState<AgentChoice>({});
  const query = useQuery({
    queryKey: ["managed-agents", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<AgentEntry[]>("agents", "GET", undefined, signal),
    retry: false,
    refetchOnWindowFocus: "always",
  });
  const applications = useQuery({
    queryKey: ["system-applications", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<Application[]>("applications", "GET", undefined, signal),
    enabled: admin,
    retry: false,
  });
  const statsQuery = useQuery({
    queryKey: ["dispatch-agent-stats", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<{
        days: number;
        agents: Record<
          string,
          {
            runs: number;
            clarify: number;
            failed: number;
            avg_ms: number | null;
          }
        >;
      }>("dispatch/agent-stats", "GET", undefined, signal),
    enabled: admin,
    retry: false,
  });
  const agentStats = statsQuery.data?.agents ?? {};
  const apps = applications.data ?? [];
  const rows = query.data ?? [];
  const items = rows.filter(
    (x) =>
      (choice.app === undefined || choice.app === (x.app_id ?? "")) &&
      (!choice.agent || choice.agent === x.id) &&
      [x.owner, x.display_name, x.app_name]
        .join(" ")
        .toLowerCase()
        .includes(q.trim().toLowerCase()),
  );
  async function openEditor(entry: AgentEntry) {
    try {
      const latest = await directoryApi<
        Pick<AgentEntry, "updated_at" | "soul" | "versions">
      >(`agents/${entry.id}/editor`);
      if (latest.updated_at !== entry.updated_at) {
        await refresh();
        toast.error("智能体已更新，请重新打开");
        return;
      }
      setAction({ mode: "edit", entry: { ...entry, ...latest } });
    } catch {
      toast.error("无法读取指令，请检查权限后重试");
    }
  }
  async function cloneAgent(entry: AgentEntry) {
    try {
      const latest = await directoryApi<Pick<AgentEntry, "soul">>(
        `agents/${entry.id}/editor`,
      );
      setAction({
        mode: "create",
        app: entry.app_id ?? undefined,
        prefill: {
          display_name: (entry.display_name + "（副本）").slice(0, 100),
          description: entry.description ?? "",
          soul: latest.soul ?? "",
          follow_up: entry.follow_up,
        },
      });
    } catch {
      toast.error("无法读取原智能体指令，请检查权限后重试");
    }
  }
  async function refresh() {
    if (action?.mode === "remove" || action?.mode === "create") {
      choose({});
      setQ("");
    }
    await Promise.all(
      [
        "agents",
        "managed-agents",
        "application-agents",
        "system-applications",
        "agent-assignments",
      ].map((key) => client.invalidateQueries({ queryKey: [key] })),
    );
  }
  return (
    <>
      <AdministrationHeading
        title="智能体管理"
        description={
          admin
            ? "按应用维护智能体、工作指令、连续追问与使用名单。"
            : "仅可修改管理范围内普通用户创建的智能体。"
        }
        actions={
          admin && (
            <div className="flex flex-wrap gap-2">
              <Button
                disabled={!apps.length || applications.isError}
                onClick={() => setAction({ mode: "create", app: choice.app })}
              >
                <Plus />
                新增智能体
              </Button>
            </div>
          )
        }
      />
      {applications.isError && (
        <p role="alert">应用加载失败，请刷新后重新授权。</p>
      )}
      {admin && applications.isSuccess && !apps.length && (
        <Link
          className="text-primary underline"
          href={ADMIN_PAGES.applications}
        >
          请先创建应用
        </Link>
      )}
      {query.isLoading ? (
        <p>正在读取智能体…</p>
      ) : query.isError ? (
        <p role="alert">无法读取，请核对管理范围或重新加载。</p>
      ) : (
        <TreeLayout
          kind="agentTree"
          tree={(close) => (
            <ManagedAgentTree
              apps={apps}
              rows={rows}
              value={choice}
              choose={(v) => {
                choose(v);
                setQ("");
                close();
              }}
            />
          )}
        >
          <div className="min-w-0 space-y-3">
            <div className="flex items-center gap-3">
              <Input
                aria-label="搜索智能体"
                placeholder="搜索智能体、应用或创建者"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
              <span className="text-muted-foreground shrink-0 text-sm">
                共 {items.length} 个
              </span>
            </div>
            {items.map((item) => (
              <article
                key={item.id}
                className="rounded-xl border p-4 shadow-xs"
              >
                <div className="flex items-start gap-3">
                  <div className="rounded-lg bg-teal-50 p-2 text-teal-700 dark:bg-teal-900/40 dark:text-teal-300">
                    <Bot size={22} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <h2 className="truncate font-semibold">
                      {item.display_name}
                    </h2>
                    <p className="text-muted-foreground mt-1 truncate text-xs">
                      {item.app_name ?? "未归属应用"} · {item.owner}
                    </p>
                  </div>
                  <span className="bg-muted rounded px-2 py-1 text-xs">
                    {item.app_id
                      ? item.all_members
                        ? "应用全员"
                        : "指定账号／部门"
                      : "未关联"}
                  </span>
                </div>
                {item.description && (
                  <p className="text-muted-foreground mt-3 line-clamp-2 text-sm">
                    {item.description}
                  </p>
                )}
                {admin &&
                  agentStats[item.id] &&
                  (() => {
                    const s = agentStats[item.id]!;
                    const clarifyRate = s.runs
                      ? Math.round((s.clarify / s.runs) * 100)
                      : 0;
                    return (
                      <div className="bg-muted/40 mt-3 flex flex-wrap gap-3 rounded-lg px-3 py-1.5 text-xs">
                        <span>
                          近 {statsQuery.data?.days ?? 30} 天调度{" "}
                          <strong>{s.runs}</strong> 次
                        </span>
                        <span
                          className={
                            clarifyRate > 30
                              ? "text-amber-700 dark:text-amber-300"
                              : ""
                          }
                        >
                          澄清率 {clarifyRate}%
                        </span>
                        {s.failed > 0 && (
                          <span className="text-destructive">
                            异常 {s.failed} 次
                          </span>
                        )}
                        {s.avg_ms !== null && <span>平均 {s.avg_ms} ms</span>}
                      </div>
                    );
                  })()}
                <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t pt-3">
                  <span className="text-muted-foreground text-xs">
                    连续追问 · {item.follow_up ? "开启" : "关闭"}
                  </span>
                  <div className="flex flex-wrap gap-2">
                    {item.app_id && (
                      <Button size="sm" variant="ghost" asChild>
                        <Link
                          href={withAdminScope(ADMIN_PAGES.studio, {
                            app: item.app_id,
                          })}
                        >
                          技能工坊
                        </Link>
                      </Button>
                    )}
                    {admin && (
                      <Button size="sm" variant="ghost" asChild>
                        <Link href={ADMIN_PAGES.routing}>调度测试</Link>
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void openEditor(item)}
                    >
                      修改
                    </Button>
                    {admin && (
                      <>
                        <Button
                          size="sm"
                          disabled={!apps.length || applications.isError}
                          variant="outline"
                          onClick={() => void cloneAgent(item)}
                        >
                          复制
                        </Button>
                        <Button
                          size="sm"
                          disabled={!apps.length || applications.isError}
                          variant="outline"
                          onClick={() =>
                            setAction({ mode: "grant", entry: item })
                          }
                        >
                          <ShieldCheck />
                          授权智能体
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="text-destructive"
                          onClick={() =>
                            setAction({ mode: "remove", entry: item })
                          }
                        >
                          <Trash2 />
                          删除
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              </article>
            ))}
            {!items.length && (
              <p className="text-muted-foreground rounded-xl border border-dashed p-8 text-center text-sm">
                当前范围内没有匹配的智能体
              </p>
            )}
          </div>
        </TreeLayout>
      )}
      {action && !query.isError && (
        <ManagedAgentDialog
          action={action}
          apps={apps}
          onClose={() => setAction(undefined)}
          refresh={refresh}
        />
      )}
    </>
  );
}
