"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  applicationLink,
  withAdminScope,
} from "@/core/organization/admin-links";
import { sourcePath } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

type Field = { table: string; column: string };
type Destination = {
  app: string;
  source: string | null;
  metric: string | null;
  section: "fields" | "metrics" | "joint" | "roles" | "assets" | "skills";
  anchor: string | null;
};
const nodeLabels = {
  field: "物理列",
  metric: "基础指标",
  formula: "复合指标",
  joint: "联合指标",
  asset: "资产版本",
  skill: "业务技能",
  agent: "智能体",
  role: "业务角色",
  glossary: "企业术语",
};
const edgeLabels = {
  field_input: "指标用列",
  formula_input: "公式输入",
  joint_input: "联合输入",
  metric_asset: "指标映射",
  joint_asset: "联合映射",
  asset_field: "资产用列",
  source_asset: "来源关联",
  asset_step: "技能步骤",
  agent_binding: "智能体绑定",
  role_impact: "授权影响",
  glossary_reference: "术语引用",
  definition_revision: "口径版本沿革",
};
const stageLabels = {
  published: "发布版本",
  historical: "历史版本",
  draft: "草稿",
  current: "当前记录",
};
const purposeLabels: Record<string, string> = {
  aggregate: "汇总",
  group: "分组",
  export: "导出",
};

type GraphNode = {
  id: string;
  version: string;
  kind: keyof typeof nodeLabels;
  stage: keyof typeof stageLabels;
  label: string;
  destination: Destination | null;
};
type Edge = {
  id: string;
  version: string;
  source: string;
  target: string;
  kind: keyof typeof edgeLabels;
  certainty: "exact" | "possible";
  status: string;
  purposes: string[];
};
type Result = {
  fields: Field[];
  nodes: GraphNode[];
  edges: Edge[];
  next_offset: number | null;
  truncated: boolean;
  revision: number;
  snapshot: string | null;
  published: boolean;
  warnings: string[];
};

export function SourceLineage(props: { appId: string; sourceId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="space-y-3 rounded-xl border p-4"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer font-semibold">字段血缘与影响</summary>
      {open && (
        <LineagePanel key={props.appId + "/" + props.sourceId} {...props} />
      )}
    </details>
  );
}

function LineagePanel({
  appId,
  sourceId,
}: {
  appId: string;
  sourceId: string;
}) {
  const { user } = useAuth();
  const [offset, setOffset] = useState(0);
  const [pageRevision, setPageRevision] = useState<number>();
  const [selected, setSelected] = useState<Field>();
  const [page, setPage] = useState({ offset: 0, snapshot: "" });
  const [mode, setMode] = useState<"graph" | "list">("graph");
  const path = sourcePath(appId, sourceId) + "/lineage";
  const columns = useQuery({
    queryKey: [
      "lineage-columns",
      user?.id,
      appId,
      sourceId,
      offset,
      pageRevision,
    ],
    queryFn: ({ signal }) =>
      directoryApi<Result>(
        path +
          "?" +
          new URLSearchParams({
            offset: String(offset),
            ...(pageRevision !== undefined
              ? { revision: String(pageRevision) }
              : {}),
          }).toString(),
        "GET",
        undefined,
        signal,
      ),
    retry: false,
  });
  const revision = columns.data?.revision;
  const result = useQuery({
    queryKey: [
      "lineage-paths",
      user?.id,
      appId,
      sourceId,
      selected,
      page,
      revision,
    ],
    enabled: !!selected && revision !== undefined,
    queryFn: ({ signal }) =>
      directoryApi<Result>(
        path +
          "?" +
          new URLSearchParams({
            ...selected!,
            offset: String(page.offset),
            revision: String(revision),
            ...(page.snapshot ? { snapshot: page.snapshot } : {}),
          }).toString(),
        "GET",
        undefined,
        signal,
      ),
    retry: false,
  });
  function showColumns(next: number) {
    setSelected(undefined);
    setPage({ offset: 0, snapshot: "" });
    setPageRevision(revision);
    setOffset(next);
  }
  return (
    <div className="space-y-3 text-sm">
      <p className="text-muted-foreground">
        按发布版本追踪依赖。来源级可能关系需结合变更内容人工复核。
      </p>
      {columns.isLoading && <p role="status">正在读取已发布列…</p>}
      {(columns.error ?? result.error) && (
        <div role="alert" className="flex flex-wrap items-center gap-2">
          {(columns.error ?? result.error)?.message}
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => {
              setPageRevision(undefined);
              setOffset(0);
              setSelected(undefined);
              setPage({ offset: 0, snapshot: "" });
              if (!offset && pageRevision === undefined) void columns.refetch();
            }}
          >
            重新读取
          </Button>
        </div>
      )}
      {columns.data && !columns.data.published && <p>当前来源暂无发布字典。</p>}
      {!!columns.data?.fields.length && (
        <label className="flex flex-wrap items-center gap-2">
          物理列
          <select
            className="bg-background min-w-0 rounded border p-2"
            value={selected ? JSON.stringify(selected) : ""}
            onChange={(event) => {
              setSelected(
                columns.data?.fields.find(
                  (field) => JSON.stringify(field) === event.target.value,
                ),
              );
              setPage({ offset: 0, snapshot: "" });
            }}
          >
            <option value="">请选择本页字段</option>
            {columns.data.fields.map((field) => (
              <option key={JSON.stringify(field)} value={JSON.stringify(field)}>
                {field.table}.{field.column}
              </option>
            ))}
          </select>
        </label>
      )}
      {columns.data && (
        <Pagination
          label="字段"
          offset={offset}
          next={columns.data.next_offset}
          change={showColumns}
        />
      )}
      {result.isLoading && <p role="status">正在读取血缘关系…</p>}
      {result.data?.warnings.map((warning) => (
        <p role="status" key={warning}>
          {warning}
        </p>
      ))}
      {(result.data?.truncated === true || (!selected && columns.data?.truncated === true)) && (
        <p role="status">目录超过扫描上限，以下结果为部分结果。</p>
      )}
      {result.data &&
        !result.error &&
        (result.data.edges.length ? (
          <>
            <div className="flex gap-2" role="group" aria-label="血缘展示方式">
              <Button
                type="button"
                size="sm"
                variant="outline"
                aria-pressed={mode === "graph"}
                onClick={() => setMode("graph")}
              >
                图谱
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                aria-pressed={mode === "list"}
                onClick={() => setMode("list")}
              >
                列表
              </Button>
            </div>
            <RelationPage
              key={JSON.stringify([
                selected,
                page.offset,
                result.data.snapshot,
              ])}
              result={result.data}
              mode={mode}
              appId={appId}
              sourceId={sourceId}
            />
            <Pagination
              label="关系"
              offset={page.offset}
              next={result.data.next_offset}
              change={(offset) =>
                setPage({ offset, snapshot: result.data?.snapshot ?? "" })
              }
            />
          </>
        ) : (
          <p>本次扫描未发现关系。</p>
        ))}
    </div>
  );
}

function Pagination({
  label,
  offset,
  next,
  change,
}: {
  label: string;
  offset: number;
  next: number | null;
  change: (offset: number) => void;
}) {
  if (!offset && next === null) return null;
  return (
    <div className="flex gap-2">
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={!offset}
        onClick={() => change(Math.max(0, offset - 40))}
      >
        上一页{label}
      </Button>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={next === null}
        onClick={() => next !== null && change(next)}
      >
        下一页{label}
      </Button>
    </div>
  );
}

function destinationLink(
  destination: Destination | null,
  app: string,
  source: string,
) {
  if (destination?.app !== app || destination.source !== source)
    return;
  const fragment = destination.anchor
    ? "#" + encodeURIComponent(destination.anchor)
    : "";
  if (destination.section === "roles") {
    return withAdminScope(ADMIN_PAGES.roles, { app, source }) + fragment;
  }
  if (destination.section === "joint")
    return applicationLink("joint", { app, source }) + fragment;
  if (destination.section === "assets" || destination.section === "skills") {
    return (
      withAdminScope(ADMIN_PAGES.studio, {
        app,
        source,
        tab: destination.section === "skills" ? "reviews" : undefined,
      }) + fragment
    );
  }
  return applicationLink("knowledge", {
    app,
    source,
    metric: destination.metric ?? undefined,
    section: destination.section,
  });
}

function downstreamEdges(edges: Edge[], focus: string): Edge[] {
  const visited = new Set([focus]);
  const pending = [focus];
  const selected = new Set<string>();
  // 逐级展示本页可达节点，遇到缺页或脏关系仍能有界结束。
  while (pending.length) {
    const node = pending.pop();
    for (const edge of edges) {
      if (edge.source !== node) continue;
      selected.add(edge.version);
      if (!visited.has(edge.target)) {
        visited.add(edge.target);
        pending.push(edge.target);
      }
    }
  }
  return edges.filter(
    (edge) => selected.has(edge.version) || edge.target === focus,
  );
}

function RelationPage({
  result,
  mode,
  appId,
  sourceId,
}: {
  result: Result;
  mode: "graph" | "list";
  appId: string;
  sourceId: string;
}) {
  const [focus, setFocus] = useState<string>();
  const [listAll, setListAll] = useState(false);
  const nodes = new Map(result.nodes.map((node) => [node.id, node]));
  const current = focus ? nodes.get(focus) : undefined;
  const related = focus ? downstreamEdges(result.edges, focus) : [];
  const href = current && destinationLink(current.destination, appId, sourceId);
  return (
    <div className="space-y-3">
      {mode === "graph" && (
        <GraphView
          result={result}
          focus={focus}
          related={related}
          select={(id) => {
            setListAll(false);
            setFocus(focus === id ? undefined : id);
          }}
        />
      )}
      {current && (
        <div className="flex flex-wrap items-center gap-2 rounded border p-2">
          <strong>
            {nodeLabels[current.kind]} · {current.label}
          </strong>
          <span className="text-muted-foreground" title={current.version}>
            {stageLabels[current.stage]} · {current.version.slice(0, 12)}
          </span>
          {href && (
            <Link className="underline" href={href}>
              打开管理页
            </Link>
          )}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => setFocus(undefined)}
          >
            清除高亮
          </Button>
          {mode === "list" && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              aria-pressed={listAll}
              onClick={() => setListAll(!listAll)}
            >
              {listAll ? "仅看高亮关系" : "显示本页全部"}
            </Button>
          )}
        </div>
      )}
      {(mode === "list" || current) && (
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            {current && !listAll && (
              <caption className="text-muted-foreground text-left">
                本页可达的下游关系与直接上游
              </caption>
            )}
            <thead>
              <tr>
                <th>起点</th>
                <th>关系</th>
                <th>终点</th>
                <th>确定性与状态</th>
              </tr>
            </thead>
            <tbody>
              {(current && !listAll ? related : result.edges).map((edge) => {
                const from = nodes.get(edge.source);
                const to = nodes.get(edge.target);
                return (
                  <tr className="border-t" key={edge.version}>
                    <td className="p-2">
                      <button
                        type="button"
                        className="text-left underline"
                        onClick={() => setFocus(edge.source)}
                      >
                        {from?.label}
                      </button>
                    </td>
                    <td>
                      {edgeLabels[edge.kind]}
                      {edge.purposes.length > 0 &&
                        " · " +
                          edge.purposes
                            .map((purpose) => purposeLabels[purpose] ?? purpose)
                            .join("、")}
                    </td>
                    <td className="p-2">
                      <button
                        type="button"
                        className="text-left underline"
                        onClick={() => setFocus(edge.target)}
                      >
                        {to?.label}
                      </button>
                    </td>
                    <td>
                      {edge.certainty === "exact" ? "确定" : "来源级可能"} ·{" "}
                      {edge.status}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const NODE_WIDTH = 156;
const COLUMN = 224;
const ROW = 74;
const PAD = 12;

function GraphView({
  result,
  focus,
  related,
  select,
}: {
  result: Result;
  focus: string | undefined;
  related: Edge[];
  select: (id: string) => void;
}) {
  // 分页可从路径中段开始。仅按本页边计算层级，每条边仍显示正确方向。
  const levels = new Map(result.nodes.map((node) => [node.id, 0]));
  let remaining = result.nodes.length;
  while (remaining > 0) {
    remaining -= 1;
    let changed = false;
    for (const edge of result.edges) {
      const level = (levels.get(edge.source) ?? 0) + 1;
      if ((levels.get(edge.target) ?? 0) < level) {
        levels.set(edge.target, level);
        changed = true;
      }
    }
    if (!changed) break;
  }
  const rows = new Map<number, number>();
  const positions = new Map(
    result.nodes.map((node) => {
      const level = levels.get(node.id) ?? 0;
      const row = rows.get(level) ?? 0;
      rows.set(level, row + 1);
      return [
        node.id,
        { x: PAD + level * COLUMN, y: PAD + row * ROW },
      ] as const;
    }),
  );
  const highlighted = new Set<string | undefined>([focus]);
  const highlightedEdges = new Set(related.map((edge) => edge.version));
  for (const edge of related) {
    highlighted.add(edge.source);
    highlighted.add(edge.target);
  }
  const width = Math.max(...rows.keys()) * COLUMN + NODE_WIDTH + PAD * 2;
  const height = Math.max(...rows.values()) * ROW + PAD;
  return (
    <>
      <p className="text-muted-foreground">
        箭头指向受影响对象。虚线表示来源级可能关系，点线表示授权影响。
      </p>
      <div
        className="max-h-[32rem] overflow-auto rounded border"
        role="region"
        aria-label="本页血缘图"
      >
        <div className="relative" style={{ width, height }}>
          <svg
            aria-hidden="true"
            className="pointer-events-none absolute inset-0"
            width={width}
            height={height}
          >
            {result.edges.map((edge) => {
              const origin = positions.get(edge.source);
              const end = positions.get(edge.target);
              if (!origin || !end) return null;
              const sx = origin.x + NODE_WIDTH;
              const sy = origin.y + 26;
              const tx = end.x;
              const ty = end.y + 26;
              const bend = (sx + tx) / 2;
              const active = !focus || highlightedEdges.has(edge.version);
              return (
                <g
                  key={edge.version}
                  className={
                    edge.kind === "role_impact"
                      ? "text-foreground"
                      : "text-muted-foreground"
                  }
                  opacity={active ? 1 : 0.2}
                >
                  <path
                    d={`M ${sx} ${sy} C ${bend} ${sy}, ${bend} ${ty}, ${tx - 2} ${ty}`}
                    fill="none"
                    stroke="currentColor"
                    strokeWidth={focus && active ? 2.3 : 1.4}
                    strokeDasharray={
                      edge.certainty === "possible"
                        ? "7 4"
                        : edge.kind === "role_impact"
                          ? "2 4"
                          : undefined
                    }
                  />
                  <path
                    d={`M ${tx - 8} ${ty - 4} L ${tx - 2} ${ty} L ${tx - 8} ${ty + 4}`}
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.4"
                  />
                </g>
              );
            })}
          </svg>
          {result.nodes.map((node) => {
            const position = positions.get(node.id);
            return (
              <button
                type="button"
                key={node.id}
                aria-pressed={focus === node.id}
                title={node.label}
                onClick={() => select(node.id)}
                className={`bg-background absolute h-[52px] rounded-md border px-2 text-left focus-visible:ring-2 ${focus === node.id ? "border-primary ring-primary ring-1" : focus && !highlighted.has(node.id) ? "opacity-45" : ""}`}
                style={{
                  left: position?.x,
                  top: position?.y,
                  width: NODE_WIDTH,
                }}
              >
                <span className="text-muted-foreground block truncate text-xs">
                  {nodeLabels[node.kind]}
                  {(node.stage === "historical" || node.stage === "draft") &&
                    " · " + stageLabels[node.stage]}
                </span>
                <span className="block truncate font-medium">{node.label}</span>
              </button>
            );
          })}
        </div>
      </div>
    </>
  );
}
