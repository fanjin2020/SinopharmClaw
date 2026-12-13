"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

type Event = {
  id: string;
  created_at: string;
  actor: string;
  action: string;
  target: string;
  changes: Record<string, unknown>;
};
export function AuditPanel({ viewer }: { viewer: string }) {
  const [open, toggle] = useState(false);
  const [offset, page] = useState(0);
  const [q, search] = useState("");
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ["permission-audit", viewer, q, offset],
    enabled: open,
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Event[]>(
        "audit?" +
          new URLSearchParams({ q, offset: String(offset) }).toString(),
        "GET",
        undefined,
        signal,
      ),
  });
  return (
    <>
      <Button variant="outline" onClick={() => toggle(true)}>
        安全审计
      </Button>
      <Dialog open={open} onOpenChange={toggle}>
        <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-3xl">
          <DialogTitle>安全审计</DialogTitle>
          <DialogDescription>
            按发生时间倒序查看授权、发布、导出及费用变更。点击记录查看差异。
          </DialogDescription>
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              page(0);
              const value = new FormData(e.currentTarget).get("q");
              search(typeof value === "string" ? value.trim() : "");
            }}
          >
            <Input
              name="q"
              aria-label="检索变更"
              placeholder="操作、操作人编号或对象编号"
            />
            <Button>查询</Button>
            <Button
              type="button"
              variant="outline"
              onClick={() => void refetch()}
            >
              刷新
            </Button>
          </form>
          {isError ? (
            <p role="alert">无法读取审计记录</p>
          ) : isFetching ? (
            <p>读取中…</p>
          ) : !data?.length ? (
            <p>没有匹配记录</p>
          ) : (
            data.map((row) => (
              <details key={row.id} className="rounded-lg border p-3 text-sm">
                <summary className="cursor-pointer">
                  <b>{row.action}</b> ·{" "}
                  {new Date(row.created_at).toLocaleString("zh-CN", {
                    timeZone: "Asia/Shanghai",
                  })}
                  <div className="text-muted-foreground mt-1 text-xs break-all">
                    操作人 {row.actor}　对象 {row.target}
                  </div>
                </summary>
                <pre className="bg-muted mt-2 max-h-60 overflow-auto p-2 text-xs whitespace-pre-wrap">
                  {JSON.stringify(row.changes, null, 2)}
                </pre>
              </details>
            ))
          )}
          <div className="flex justify-between">
            <Button disabled={!offset} onClick={() => page(offset - 50)}>
              上一页
            </Button>
            <Button
              disabled={data?.length !== 50}
              onClick={() => page(offset + 50)}
            >
              下一页
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
