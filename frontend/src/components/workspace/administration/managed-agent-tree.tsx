"use client";

import { Bot, ChevronRight, Folder, Layers3 } from "lucide-react";

import type {
  Application,
  ManagedAgent,
} from "@/core/organization/applications";
import { cn } from "@/lib/utils";

export type AgentEntry = ManagedAgent & {
  app_id: string | null;
  app_name: string | null;
  description: string;
  soul?: string;
  versions?: {
    id: string;
    status: string;
    created_at: string;
    title?: string;
  }[];
  updated_at: string;
  follow_up: boolean;
  all_members: boolean | null;
};
export type AgentChoice = { app?: string; agent?: string };

export function ManagedAgentTree({
  apps,
  rows,
  value,
  choose,
}: {
  apps: Application[];
  rows: AgentEntry[];
  value: AgentChoice;
  choose: (v: AgentChoice) => void;
}) {
  const byApp = new Map<string, AgentEntry[]>();
  for (const row of rows) {
    const key = row.app_id ?? "";
    const bucket = byApp.get(key) ?? [];
    bucket.push(row);
    byApp.set(key, bucket);
  }
  const groups = new Map(apps.map((app) => [app.id, app.name]));
  for (const row of rows)
    if (row.app_id && row.app_name) groups.set(row.app_id, row.app_name);
  groups.set("", "未归属应用");
  const style =
    "hover:bg-muted flex w-full min-w-0 items-center gap-2 rounded-md px-2 py-2 text-left text-sm";
  const current =
    "bg-teal-50 font-semibold text-teal-800 dark:bg-teal-900/40 dark:text-teal-200";
  return (
    <nav
      aria-label="应用与智能体树"
      className="bg-background max-h-72 overflow-auto rounded-xl border p-2 xl:max-h-[68dvh]"
    >
      <button
        type="button"
        className={cn(style, value.app === undefined && current)}
        onClick={() => choose({})}
      >
        <Layers3 className="size-4" />
        全部智能体<span className="ml-auto text-xs">{rows.length}</span>
      </button>
      {[...groups].map(([key, name]) => {
        const items = byApp.get(key) ?? [];
        return (
          <details
            className="group mt-1"
            key={key}
            open={value.app === key || items.length > 0}
          >
            <summary
              className={cn(
                "hover:bg-muted flex cursor-pointer list-none items-center gap-1 rounded-md pl-1",
                value.app === key && !value.agent && current,
              )}
            >
              <ChevronRight className="size-4 shrink-0 transition-transform group-open:rotate-90" />
              <button
                className={style}
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  choose({ app: key });
                }}
              >
                <Folder className="size-4 shrink-0 text-teal-600" />
                <span className="truncate">{name}</span>
                <small className="ml-auto">{items.length}</small>
              </button>
            </summary>
            <div className="ml-3 border-l pl-2">
              {items.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  className={cn(style, value.agent === item.id && current)}
                  onClick={() => choose({ app: key, agent: item.id })}
                >
                  <Bot className="size-4 shrink-0" />
                  <span className="truncate" title={item.owner}>
                    {item.display_name}
                  </span>
                </button>
              ))}
              {!items.length && (
                <p className="text-muted-foreground py-2 pl-3 text-xs">
                  暂无智能体
                </p>
              )}
            </div>
          </details>
        );
      })}
    </nav>
  );
}
