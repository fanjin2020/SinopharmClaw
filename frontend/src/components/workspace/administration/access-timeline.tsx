"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

type Event = {
  id: string;
  created_at: string;
  actor: string;
  account: string;
  user_id: string;
  application?: string;
  department?: string;
  approval?: string;
  action: string;
  field: string;
  before: string;
  after: string;
};

export function Timeline({ viewer, uid }: { viewer: string; uid?: string }) {
  const [offset, page] = useState(0);
  const [filter, search] = useState("");
  const params = new URLSearchParams(filter);
  if (uid) params.set("account", uid);
  params.set("offset", String(offset));
  const path = `access-timeline?${params.toString()}` as const;
  const query = useQuery({
    queryKey: ["access-timeline", viewer, path],
    queryFn: ({ signal }) =>
      directoryApi<Event[]>(path, "GET", undefined, signal),
    gcTime: 0,
    retry: false,
  });

  return (
    <section className="space-y-3 text-sm">
      <p>
        {uid
          ? "仅显示当前辖区内、发生时有明确归属的可见变更。操作人和跨区详情已隐藏。"
          : "按事件发生时的账号和部门查询。历史记录未采集的变更请在原始审计中查阅。"}
      </p>
      <form
        className="grid gap-2 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault();
          const values = new URLSearchParams();
          new FormData(e.currentTarget).forEach((value, key) => {
            if (typeof value === "string" && value.trim())
              values.set(key, value.trim());
          });
          page(0);
          search(values.toString());
        }}
      >
        {!uid && (
          <Input
            name="account"
            aria-label="账号"
            placeholder="账号或账号编号"
          />
        )}
        <Input
          name="application"
          aria-label="应用"
          placeholder="应用名称或编号"
        />
        <Input
          name="department"
          aria-label="部门"
          placeholder="部门名称或编号"
        />
        <Input
          name="approval"
          aria-label="审批编号"
          placeholder="审批编号"
          maxLength={36}
        />
        <label>
          开始日期（北京时间）
          <Input name="start" type="date" />
        </label>
        <label>
          截止日期（北京时间）
          <Input name="end" type="date" />
        </label>
        <Button>筛选时间线</Button>
        <Button
          type="button"
          variant="outline"
          onClick={() => void query.refetch()}
        >
          刷新时间线
        </Button>
      </form>
      {query.isError ? (
        <p role="alert">无法读取，请检查日期和审计权限。</p>
      ) : query.isFetching ? (
        <p>读取中…</p>
      ) : !query.data?.length ? (
        <p>没有匹配的授权变更</p>
      ) : (
        <ol className="border-l pl-4">
          {query.data.map((event) => (
            <li className="space-y-1 border-b py-3 break-words" key={event.id}>
              <p className="text-muted-foreground">
                {new Date(event.created_at).toLocaleString("zh-CN", {
                  timeZone: "Asia/Shanghai",
                })}
                {" · "}
                {event.action}
              </p>
              <p>
                {event.actor} → <strong>{event.account}</strong>
              </p>
              <p>
                {[event.application, event.department, event.field]
                  .filter(Boolean)
                  .join(" / ")}
              </p>
              <p>
                {event.before} → {event.after}
              </p>
              {event.approval && <p>审批编号　{event.approval}</p>}
            </li>
          ))}
        </ol>
      )}
      <div className="flex justify-between">
        <Button disabled={!offset} onClick={() => page(offset - 50)}>
          上一页
        </Button>
        <Button
          disabled={query.data?.length !== 50}
          onClick={() => page(offset + 50)}
        >
          下一页
        </Button>
      </div>
    </section>
  );
}
