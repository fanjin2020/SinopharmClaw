"use client";

import { ArrowRight, CheckCircle2, TriangleAlert } from "lucide-react";

import type { Knowledge } from "@/core/organization/applications";
import { displayName } from "@/core/organization/knowledge-review";

// 展示与服务端相同的单向多对一公司路径。编辑中的缺口和歧义在发布前可见。
function trace(draft: Knowledge, start: string) {
  const seen = new Set<string>();
  const edges: { from: string; target: string }[] = [];
  let key = start;
  while (!seen.has(key)) {
    seen.add(key);
    const t = draft.tables[key];
    if (!t?.enabled) return { edges, error: "待启用业务表 " + key };
    if (t.company_key)
      return {
        edges,
        end: key + "." + t.company_key,
        mode: t.mode === "code" ? "公司编码" : "公司 ID",
      };
    const options = draft.relations.filter((r) => r.enabled && r.left === key);
    const edge = options[0];
    if (!edge) return { edges, error: key + " 缺少通往公司的关联" };
    if (options.length > 1)
      return { edges, error: key + " 有多条公司路径，请保留一条" };
    edges.push({
      from: key + "." + edge.column,
      target: edge.right + "." + edge.target,
    });
    key = edge.right;
  }
  return { edges, error: "发现循环关联，请核对 " + key };
}

export function RelationMap({
  draft,
  initial: start,
  select,
}: {
  draft: Knowledge;
  initial: string;
  select: (name: string) => void;
}) {
  const route = trace(draft, start);
  return (
    <section className="bg-muted/20 space-y-3 rounded-xl border p-4 text-sm">
      <div className="flex flex-wrap items-center gap-3">
        <strong>公司权限路径</strong>
        <select
          aria-label="路径起点"
          className="bg-background max-w-full min-w-0 rounded-md border p-2"
          value={start}
          onChange={(e) => select(e.target.value)}
        >
          {Object.entries(draft.tables).map(([k, t]) => (
            <option key={k} value={k}>
              {displayName(k, t.label)}
            </option>
          ))}
        </select>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {route.edges.map((e) => (
          <div key={e.from} className="flex flex-wrap items-center gap-2">
            <span className="bg-background rounded-md border px-3 py-2">
              {e.from}
            </span>
            <ArrowRight size={16} aria-label="关联至" />
            <span className="bg-background rounded-md border px-3 py-2">
              {e.target}
            </span>
            <ArrowRight size={16} aria-label="追溯至" />
          </div>
        ))}
        {route.error ? (
          <span className="flex items-center gap-2 rounded-lg border border-amber-600/40 bg-amber-500/10 px-3 py-2">
            <TriangleAlert size={16} />
            {route.error}
          </span>
        ) : (
          <span className="flex items-center gap-2 rounded-lg border border-emerald-600/30 bg-emerald-500/10 px-3 py-2">
            <CheckCircle2 size={16} />
            {route.mode} · {route.end}
          </span>
        )}
      </div>
      <p className="text-muted-foreground text-xs">
        每条箭头都需核实业务含义和目标唯一性。左右两表都有直接公司字段时，维度关联会再次校验公司一致性。
      </p>
    </section>
  );
}
