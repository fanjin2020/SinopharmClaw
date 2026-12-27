"use client";
import { useMutation, useQuery } from "@tanstack/react-query";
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

import { Timeline } from "./access-timeline";
import { GrantOffer, OfferRequest, ReviewQueue } from "./request-review";

type Scope = {
  active: boolean;
  partial: boolean;
  regional_admin?: boolean;
  audit_reader?: boolean;
  grants?: {
    name: string;
    code: string;
    include_descendants: boolean;
    valid_until?: string;
  }[];
  companies: { code: string; name: string }[];
  applications: {
    app: string;
    source: string;
    roles: string[];
    agents: string[];
    metrics?: {
      source: string;
      name: string;
      actions: string[];
      minimum: number;
    }[];
  }[];
};

type Option = { id: string; name: string };
type DiagnosisOptions = {
  applications: Option[];
  agents: Option[];
  metrics: { source: string; label: string; name: string }[];
  joints: Option[];
  skills: (Option & { revision: number })[];
};

type Diagnosis = {
  executable: boolean;
  outcome: string;
  bound?: boolean;
  roles?: string[];
  scope?: { code: string; name: string }[];
  version?: string;
  export_allowed?: boolean;
  export_formats?: string[];
  references?: boolean;
  sources?: {
    name: string;
    version: string;
    tables: string[];
    fields: { table: string; column: string; actions: string[] }[];
  }[];
};

const outcomes: Record<string, string> = {
  account_missing: "账号不存在",
  account_disabled: "账号已停用",
  employment_inactive: "所绑定的任职已失效",
  application_denied: "当前无该应用使用权，或应用已停用",
  agent_wrong_application: "智能体没有绑定到所选应用",
  agent_denied: "账号未获分配此智能体",
  agent_config_invalid: "智能体配置需要修正",
  agent_capability: "智能体未启用所需的数据查询或技能能力",
  role_denied: "该应用没有生效的业务角色",
  organization_denied: "公司编码不唯一，或组织范围未获授权",
  publication_unavailable: "所选发布版本、来源或关联资产当前不可用",
  table_or_column_denied: "表、字段用途或披露计划所需权限不足",
  skill_plan_denied: "技能绑定、受众、资产或查询权限未通过当前校验",
  plan_invalid: "当前条件无法编译为发布计划",
  plan_ready: "计划可执行",
};

function DiagnosisForm({ uid, viewer }: { uid: string; viewer: string }) {
  const [app, setApp] = useState("");
  const [agent, setAgent] = useState("");
  const [resource, setResource] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [company, setCompany] = useState("");
  const [group, setGroup] = useState("");
  const [monthly, setMonthly] = useState(false);
  const endpoint = `effective/${uid}/diagnosis` as const;
  const applications = useQuery({
    queryKey: [endpoint, viewer, "applications"],
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<DiagnosisOptions>(
        `${endpoint}-options`,
        "GET",
        undefined,
        signal,
      ),
  });
  const catalog = useQuery({
    queryKey: [endpoint, viewer, app, agent],
    enabled: !!app,
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<DiagnosisOptions>(
        `${endpoint}-options?${new URLSearchParams({ app, agent })}`,
        "GET",
        undefined,
        signal,
      ),
  });
  const mutation = useMutation({
    mutationFn: (body: unknown) =>
      directoryApi<Diagnosis>(endpoint, "POST", body),
  });
  const skill = resource.startsWith("s:") ? resource.slice(2) : "";
  const metricKey = (item: DiagnosisOptions["metrics"][number]) =>
    `m:${JSON.stringify([item.source, item.name])}`;
  const metric = catalog.data?.metrics.find(
    (item) => metricKey(item) === resource,
  );
  const selectedSkill = catalog.data?.skills.find(
    (entry) => entry.id === skill,
  );
  const joint = catalog.data?.joints.find(
    (entry) => `j:${entry.id}` === resource,
  );
  const result = mutation.data;
  const selectClass = "w-full rounded-md border bg-background px-2 py-2";

  return (
    <section className="space-y-3 rounded-xl border p-4 text-sm">
      <h3 className="font-semibold">权限诊断</h3>
      <p>
        预检只评估授权和查询计划。实际可披露结果、命中组数和样本限制需通过正式查询核验。
      </p>
      <form
        onChange={() => mutation.reset()}
        onSubmit={(event) => {
          event.preventDefault();
          if (selectedSkill && start) {
            mutation.mutate({
              kind: "skill",
              app,
              agent,
              skill,
              trial: {
                month: start,
                end_month: end || null,
                companies: company.trim() ? [company.trim()] : [],
              },
            });
          } else if (joint && start && company.trim()) {
            mutation.mutate({
              kind: "joint",
              app,
              agent,
              joint: joint.id,
              query: {
                company_code: company.trim(),
                start: Number(start.replace("-", "")),
                end: Number((end || start).replace("-", "")),
              },
            });
          } else if (metric) {
            mutation.mutate({
              kind: "metric",
              app,
              agent,
              source: metric.source,
              query: {
                metrics: [metric.name],
                company_code: company.trim() || null,
                period_start: start ? Number(start.replace("-", "")) : null,
                period_end: start
                  ? Number((end || start).replace("-", ""))
                  : null,
                group,
                monthly,
              },
            });
          }
        }}
      >
        <fieldset className="space-y-3" disabled={mutation.isPending}>
          <div className="grid gap-2 sm:grid-cols-2">
            <label>
              应用
              <select
                className={selectClass}
                value={app}
                onChange={(event) => {
                  setApp(event.target.value);
                  setAgent("");
                  setResource("");
                }}
              >
                <option value="">请选择应用</option>
                {applications.data?.applications.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              智能体
              <select
                className={selectClass}
                value={agent}
                onChange={(event) => {
                  setAgent(event.target.value);
                  setResource("");
                }}
              >
                <option value="">请选择智能体</option>
                {catalog.data?.agents.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label>
            已发布指标或技能
            <select
              className={selectClass}
              value={resource}
              onChange={(event) => setResource(event.target.value)}
              disabled={!agent || catalog.isFetching}
            >
              <option value="">请选择诊断资源</option>
              <optgroup label="指标">
                {catalog.data?.metrics.map((item) => (
                  <option key={metricKey(item)} value={metricKey(item)}>
                    {item.label} / {item.name}
                  </option>
                ))}
              </optgroup>
              <optgroup label="联合指标">
                {catalog.data?.joints.map((item) => (
                  <option key={item.id} value={`j:${item.id}`}>
                    {item.name}
                  </option>
                ))}
              </optgroup>
              <optgroup label="技能">
                {catalog.data?.skills.map((item) => (
                  <option key={item.id} value={`s:${item.id}`}>
                    {item.name} · V{item.revision}
                  </option>
                ))}
              </optgroup>
            </select>
          </label>
          <div className="grid gap-2 sm:grid-cols-2">
            <label>
              起始月份
              <Input
                type="month"
                value={start}
                onChange={(event) => setStart(event.target.value)}
                required={!!skill || !!joint}
              />
            </label>
            <label>
              截止月份
              <Input
                type="month"
                value={end}
                onChange={(event) => setEnd(event.target.value)}
                disabled={!start}
              />
            </label>
            <label>
              {joint ? "公司编码" : "公司编码（可选）"}
              <Input
                value={company}
                maxLength={255}
                required={!!joint}
                onChange={(event) => setCompany(event.target.value)}
              />
            </label>
            {metric && (
              <label>
                分组字段（可选）
                <Input
                  value={group}
                  maxLength={100}
                  onChange={(event) => setGroup(event.target.value)}
                />
              </label>
            )}
          </div>
          {metric && (
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={monthly}
                onChange={(event) => setMonthly(event.target.checked)}
              />
              按月统计
            </label>
          )}
          <Button
            type="submit"
            size="sm"
            disabled={
              !agent ||
              catalog.isFetching ||
              (!metric && !selectedSkill && !joint) ||
              (!!skill && !start) ||
              (!!joint && (!start || !company.trim())) ||
              (!!metric && monthly && !start)
            }
          >
            {mutation.isPending ? "正在诊断…" : "检查计划权限"}
          </Button>
        </fieldset>
      </form>
      {app && agent && (!resource || result?.outcome === "agent_denied") && (
        <OfferRequest
          key={JSON.stringify([uid, app, agent, mutation.variables])}
          uid={uid}
          app={app}
          agent={agent}
          plan={
            result?.outcome === "agent_denied" ? mutation.variables : undefined
          }
        />
      )}
      {(applications.isError || catalog.isError || mutation.isError) && (
        <p role="alert">权限诊断失败，请核对条件后重试。</p>
      )}
      {result && (
        <div className="space-y-2 border-t pt-3" role="status">
          <p className="font-semibold">
            {result.executable
              ? outcomes.plan_ready
              : `计划不可执行 · ${outcomes[result.outcome] ?? "校验未通过"}`}
          </p>
          {result.bound !== undefined && (
            <p>
              员工绑定　{result.bound ? "已绑定" : "未绑定，以账号授权判定"}
            </p>
          )}
          {result.roles && (
            <p>业务角色　{result.roles.join("、") || "未分配"}</p>
          )}
          {result.scope && (
            <p>
              部门授权　
              {result.scope
                .map((unit) => `${unit.code} ${unit.name}`)
                .join("、") || "无"}
            </p>
          )}
          {result.version && <p>发布版本　{result.version}</p>}
          {result.export_allowed !== undefined && (
            <p>
              导出用途　{result.export_allowed ? "已授权" : "未授权"}
              {!!result.export_formats?.length &&
                `（${result.export_formats.join("、")}）`}
            </p>
          )}
          <p>可披露结果　未评估</p>
          {result.references && (
            <p>制度引用已核对登记和有效期，内容与可访问性由正式执行核验。</p>
          )}
          {result.sources?.map((source, index) => (
            <details key={`${source.version}:${index}`}>
              <summary>
                {source.name} · {source.version}
              </summary>
              <p>授权表　{source.tables.join("、")}</p>
              {source.fields.map((field, fieldIndex) => (
                <p key={fieldIndex}>
                  {field.table} / {field.column}　
                  {field.actions
                    .map(
                      (action) =>
                        ({ aggregate: "汇总", group: "分组", export: "导出" })[
                          action
                        ] ?? action,
                    )
                    .join("、")}
                </p>
              ))}
            </details>
          ))}
        </div>
      )}
    </section>
  );
}

export function EffectiveAccess({
  uid,
  account,
  viewer,
}: {
  uid: string;
  account: string;
  viewer: string;
}) {
  const [open, toggle] = useState(false);
  const [review, showReview] = useState(false);
  const [timeline, showTimeline] = useState(false);
  const query = useQuery({
    queryKey: ["effective", viewer, uid],
    enabled: open,
    refetchOnMount: "always",
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Scope>(`effective/${uid}`, "GET", undefined, signal),
  });
  const result = query.data;
  const reader = useMutation({
    mutationFn: (enabled: boolean) =>
      directoryApi(`audit-readers/${uid}`, "PUT", { enabled }),
    onSuccess: async () => {
      await query.refetch();
    },
  });
  return (
    <>
      <Button variant="outline" onClick={() => toggle(true)}>
        有效权限
      </Button>
      <Dialog open={open} onOpenChange={toggle}>
        <DialogContent className="max-h-[82dvh] overflow-y-auto sm:max-w-2xl">
          <DialogTitle>有效权限 · {account}</DialogTitle>
          <DialogDescription>
            显示当前生效的授权路径。部门决定查询范围，智能体名单只决定使用资格。
          </DialogDescription>
          {open && result && !result.partial && (
            <DiagnosisForm key={`${viewer}:${uid}`} uid={uid} viewer={viewer} />
          )}
          {open && result && (
            <details onToggle={(event) => showReview(event.currentTarget.open)}>
              <summary className="cursor-pointer">补权申请与审批</summary>
              {review && (
                <div className="space-y-3 pt-3">
                  {result.active && uid !== viewer && (
                    <GrantOffer viewer={viewer} uid={uid} />
                  )}
                  <ReviewQueue viewer={viewer} uid={uid} />
                </div>
              )}
            </details>
          )}
          {open && result?.partial && result.audit_reader && (
            <details
              onToggle={(event) => showTimeline(event.currentTarget.open)}
            >
              <summary className="cursor-pointer">
                辖区授权时间线（只读）
              </summary>
              {timeline && <Timeline viewer={viewer} uid={uid} />}
            </details>
          )}
          {open &&
            result &&
            !result.partial &&
            (result.regional_admin === true ||
              result.audit_reader === true) && (
              <div>
                <Button
                  variant="outline"
                  disabled={reader.isPending}
                  onClick={() => reader.mutate(!result.audit_reader)}
                >
                  {result.audit_reader
                    ? "撤销辖区审计只读授权"
                    : "开放辖区审计只读权限"}
                </Button>
                {reader.isError && <p role="alert">{reader.error.message}</p>}
              </div>
            )}
          {query.isFetching ? (
            <p>正在核验…</p>
          ) : query.isError || !result ? (
            <p role="alert">无法核验账号权限</p>
          ) : !result.active ? (
            <p>账号已停用或任职已失效</p>
          ) : (
            <>
              {result.partial && (
                <p className="text-sm">
                  仅显示你管理范围内的部门、应用及智能体。
                </p>
              )}
              <details>
                <summary className="cursor-pointer">
                  部门范围 · {result.companies.length} 个
                </summary>
                {result.companies.map((c) => (
                  <div key={c.code + c.name} className="p-1 text-sm">
                    {c.code} · {c.name}
                  </div>
                ))}
              </details>
              {!!result.grants?.length && (
                <details>
                  <summary className="cursor-pointer">
                    部门直接授权及有效期
                  </summary>
                  {result.grants.map((grant, index) => (
                    <p key={index} className="py-1 text-sm">
                      {grant.code} · {grant.name} ·{" "}
                      {grant.include_descendants ? "含下级" : "本部门"}
                      {" · "}
                      {grant.valid_until
                        ? `至 ${grant.valid_until}`
                        : "未设截止日"}
                    </p>
                  ))}
                </details>
              )}
              {result.applications.length === 0 && <p>当前无应用使用权</p>}
              {result.applications.map((a) => (
                <section
                  className="space-y-2 rounded-xl border p-4 text-sm"
                  key={a.app}
                >
                  <h3 className="font-semibold">
                    {a.app} · {a.source}
                  </h3>
                  <p>
                    业务角色　{a.roles.join("、") || "未分配，不能查询业务数据"}
                  </p>
                  <p>智能体　{a.agents.join("、") || "无可用智能体"}</p>
                  {!!a.metrics?.length && (
                    <details>
                      <summary className="cursor-pointer">
                        可用字段与用途 · {a.metrics.length} 项
                      </summary>
                      {a.metrics.map((m, index) => (
                        <p key={index} className="border-t py-2">
                          {m.source} / {m.name}　
                          {m.actions
                            .map((action) =>
                              action === "aggregate"
                                ? "汇总"
                                : action === "group"
                                  ? "分组"
                                  : "导出",
                            )
                            .join("、")}{" "}
                          · 最小样本 {m.minimum}
                        </p>
                      ))}
                    </details>
                  )}
                </section>
              ))}
            </>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
