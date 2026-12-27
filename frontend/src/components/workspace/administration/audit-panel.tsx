"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import { Timeline } from "./access-timeline";
import { ReviewQueue } from "./request-review";

// 新事件使用稳定的字段名，历史中文键和未知字段原样保留。
const labels = new Map(
  Object.entries({
    account: "账号",
    account_ids: "账号列表",
    app_id: "应用",
    app_ids: "涉及应用",
    agent_id: "智能体",
    company_ids: "公司",
    department_ids: "部门",
    company_count: "公司数量",
    department_count: "部门数量",
    kind: "组织类别",
    changed_fields: "变动字段",
    source_ids: "涉及数据源",
    source_id: "数据源",
    source_history_complete: "来源记录完整",
    all_members: "应用全员",
    old_resources: "原资源",
    new_resources: "现资源",
    field_grants: "字段授权",
    diagnosis: "诊断分类",
    resource_kind: "诊断资源类型",
    joint_id: "联合指标",
    people_access: "人员权限",
    payroll_access: "薪资权限",
    rate: "费率",
    total_amount: "金额",
    run_count: "运行数",
    run_id: "运行编号",
    metric: "指标",
    metrics: "指标列表",
    operation: "统计方式",
    revision: "版本",
    skill_id: "业务技能",
    export_allowed: "允许导出",
  }),
);

function displayChanges(changes: Record<string, unknown>) {
  return Object.fromEntries(
    Object.entries(changes).map(([key, value]) => {
      const label = labels.get(key);
      const name = label && !Object.hasOwn(changes, label) ? label : key;
      if (key === "kind" && value === "company") return [name, "公司"];
      if (key === "kind" && value === "department") return [name, "部门"];
      return [name, value];
    }),
  );
}

type Event = {
  id: string;
  created_at: string;
  actor: string;
  action: string;
  target: string;
  changes: Record<string, unknown>;
};
export function AuditPanel({ viewer }: { viewer: string }) {
  const [mode, setMode] = useState("events");
  const [offset, page] = useState(0);
  const [q, search] = useState("");
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ["permission-audit", viewer, q, offset],
    enabled: mode === "events",
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Event[]>(
        `audit?${new URLSearchParams({ q, offset: String(offset) }).toString()}`,
        "GET",
        undefined,
        signal,
      ),
  });
  return (
    <section className="space-y-4">
      <nav className="flex flex-wrap gap-2" aria-label="审计视图">
        {Object.entries({
          events: "原始审计",
          timeline: "授权时间线",
          queue: "待审批申请",
        }).map(([key, label]) => (
          <Button
            key={key}
            variant={key === mode ? "default" : "outline"}
            onClick={() => setMode(key)}
          >
            {label}
          </Button>
        ))}
      </nav>
      {mode === "timeline" ? (
        <Timeline viewer={viewer} />
      ) : mode === "queue" ? (
        <ReviewQueue viewer={viewer} />
      ) : (
        <>
          <form
            className="flex flex-wrap gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              page(0);
              const value = new FormData(e.currentTarget).get("q");
              search(typeof value === "string" ? value.trim() : "");
            }}
          >
            <Input
              name="q"
              className="min-w-44 flex-1"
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
                  {JSON.stringify(displayChanges(row.changes), null, 2)}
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
        </>
      )}
    </section>
  );
}
