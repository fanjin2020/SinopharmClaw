"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useAuth } from "@/core/auth/AuthProvider";
import { sourcePath } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

type Field = { table: string; column: string };
type Result = {
  fields: Field[];
  rows: {
    kind: string;
    label: string;
    parent: string;
    certainty: string;
    status: string;
  }[];
  next_offset: number | null;
  truncated: boolean;
  revision: number;
  published: boolean;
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
  const [resultOffset, setResultOffset] = useState(0);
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
      resultOffset,
      revision,
    ],
    enabled: !!selected && revision !== undefined,
    queryFn: ({ signal }) =>
      directoryApi<Result>(
        path +
          "?" +
          new URLSearchParams({
            ...selected!,
            offset: String(resultOffset),
            revision: String(revision),
          }).toString(),
        "GET",
        undefined,
        signal,
      ),
    retry: false,
  });
  function showColumns(next: number) {
    setSelected(undefined);
    setResultOffset(0);
    setPageRevision(revision);
    setOffset(next);
  }
  return (
    <div className="space-y-3 text-sm">
      <p className="text-muted-foreground">
        按发布版本追踪依赖。「来源级可能」需结合变更内容人工复核。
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
              setResultOffset(0);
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
              setResultOffset(0);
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
      {columns.data && (offset > 0 || columns.data.next_offset !== null) && (
        <div className="flex gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={!offset}
            onClick={() => showColumns(Math.max(0, offset - 40))}
          >
            上一页字段
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={columns.data.next_offset === null}
            onClick={() => showColumns(columns.data?.next_offset ?? offset)}
          >
            下一页字段
          </Button>
        </div>
      )}
      {result.isLoading && <p role="status">正在读取下游依赖…</p>}
      {result.data && !result.data.rows.length && (
        <p>本次扫描未发现下游引用。</p>
      )}
      {result.data?.truncated && (
        <p role="status">目录超过扫描上限，以下结果为部分结果。</p>
      )}
      {!!result.data?.rows.length && (
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead>
              <tr>
                <th>对象</th>
                <th>来源</th>
                <th>影响范围</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {result.data.rows.map((row, index) => (
                <tr className="border-t" key={resultOffset + index}>
                  <td className="p-2">
                    {row.kind} · {row.label}
                  </td>
                  <td>{row.parent}</td>
                  <td>{row.certainty}</td>
                  <td>{row.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {result.data &&
        (resultOffset > 0 || result.data.next_offset !== null) && (
          <div className="flex gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={!resultOffset}
              onClick={() => setResultOffset(Math.max(0, resultOffset - 40))}
            >
              上一页关系
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={result.data.next_offset === null}
              onClick={() =>
                setResultOffset(result.data?.next_offset ?? resultOffset)
              }
            >
              下一页关系
            </Button>
          </div>
        )}
    </div>
  );
}
