"use client";

import { useState } from "react";
import type { FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { SourcePath } from "@/core/api/business-routes";
import { directoryApi } from "@/core/organization/directory";

const fieldLabels = {
  company: "组织编码字段",
  ledger: "账套字段",
  month: "月份字段",
  status: "状态字段",
  batch: "批次字段",
  changed_at: "状态变更时间字段",
} as const;

const stateLabels = {
  open: "开放",
  arrived: "已到数",
  closed: "已关账",
  reopened: "重开",
  corrected: "更正",
  withdrawn: "撤回",
} as const;
type StateCode = keyof typeof stateLabels;

interface Contract {
  enabled: boolean;
  scheduled: boolean;
  view: string | null;
  api_path: string | null;
  rows_path: string;
  fields: Record<keyof typeof fieldLabels, string>;
  states: Record<string, StateCode>;
  ledgers: Record<string, string[]>;
  from_month: number;
}

interface Observation {
  company: string;
  ledger: string;
  month: number;
  state: string;
  batch: string;
  changed_at: string;
  revision: number;
  can_confirm: boolean;
}

interface Review {
  source_revision: number;
  revision: number;
  contract: Contract | null;
  reviewer: string | null;
  current: boolean;
  fresh: boolean;
  health: "unconfigured" | "unobserved" | "timeout" | "unavailable" | "ok";
  observed_at: string | null;
  items: Observation[];
  approved_closed_through: number | null;
  impact: {
    assets: {
      id: string;
      version: number;
      name: string;
      closed_through: string | null;
    }[];
    truncated: boolean;
  };
  tables: string[];
}

interface Props {
  path: SourcePath;
  sourceRevision: number;
  kind: string;
}

function parsePairs(input: string) {
  const entries = input
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const [left, right, ...rest] = line.split("=").map((part) => part.trim());
      if (!left || !right || rest.length) {
        throw new Error("请按每行一组“编码=取值”填写审批配置。");
      }
      return [left, right] as const;
    });
  if (entries.length !== new Set(entries.map(([key]) => key)).size) {
    throw new Error("组织或状态编码重复，请核对对应关系。");
  }
  return Object.fromEntries(entries);
}

const pageSize = 24;

export function ClosingPanel({ path, sourceRevision, kind }: Props) {
  if (kind !== "database" && kind !== "api") return null;
  return <Panel key={path + "/" + sourceRevision} path={path} kind={kind} />;
}

function Panel({ path, kind }: Pick<Props, "path" | "kind">) {
  const [data, setData] = useState<Review>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState(false);
  const [page, setPage] = useState(0);
  const url = `${path}/closing` as const;
  const config = data?.contract;

  async function action(
    suffix: "" | "/probe" | "/confirm" = "",
    method: "GET" | "PUT" | "POST" = "GET",
    body?: unknown,
  ) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (method === "POST" && !suffix) throw new Error("请选择核对或确认操作");
      const next =
        method === "GET"
          ? await directoryApi<Review>(url)
          : method === "PUT"
            ? await directoryApi<Review>(url, "PUT", body)
            : await directoryApi<Review>(
                suffix === "/probe" ? `${url}/probe` : `${url}/confirm`,
                "POST",
                body,
              );
      setData(next);
      setPage(0);
      if (method === "PUT") {
        setEditing(false);
        setNotice("关账状态来源审批已更新。");
      } else if (suffix === "/confirm") {
        setNotice("负责人已确认此组织、账套和月份。");
      }
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : "无法读取或更新关账状态。",
      );
    } finally {
      setBusy(false);
    }
  }

  function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data) return;
    const form = new FormData(event.currentTarget);
    const value = (key: string) => {
      const raw = form.get(key);
      return typeof raw === "string" ? raw.trim() : "";
    };
    try {
      const states = parsePairs(value("states"));
      if (
        Object.values(states).some(
          (state) => !Object.hasOwn(stateLabels, state),
        )
      ) {
        throw new Error("状态映射包含未列出的取值，请核对后提交。");
      }
      const ledgers = Object.fromEntries(
        Object.entries(parsePairs(value("ledgers"))).map(([company, list]) => [
          company,
          list.split(/[,，]/).map((ledger) => ledger.trim()),
        ]),
      );
      void action("", "PUT", {
        source_revision: data.source_revision,
        expected_revision: data.revision,
        reviewer: value("reviewer") || null,
        contract: {
          enabled: true,
          scheduled: form.has("scheduled"),
          view: kind === "database" ? value("view") : null,
          api_path: kind === "api" ? value("api_path") : null,
          rows_path: value("rows_path"),
          from_month: Number(value("from_month")),
          fields: Object.fromEntries(
            Object.keys(fieldLabels).map((key) => [key, value(key)]),
          ),
          states,
          ledgers,
        },
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "请核对审批配置。");
    }
  }

  function withdraw() {
    if (!data || !config) return;
    void action("", "PUT", {
      source_revision: data.source_revision,
      expected_revision: data.revision,
      reviewer: data.reviewer,
      contract: { ...config, enabled: false, scheduled: false },
    });
  }

  const status = data
    ? !config
      ? "待审批状态来源"
      : !data.current
        ? "审批已撤回或版本已变化"
        : data.fresh
          ? "已读取权威状态"
          : {
              unconfigured: "待审批状态来源",
              unobserved: "待运行探针",
              timeout: "状态来源超时",
              unavailable: "状态来源暂不可用",
              ok: "观测已超时，请更新状态",
            }[data.health]
    : "";

  return (
    <section
      className="space-y-3 rounded-xl border p-4"
      aria-label="关账状态探针"
    >
      <h3 className="font-semibold">关账状态探针</h3>
      <p className="text-muted-foreground text-sm">
        依据已批准的状态来源，按组织、账套和月份生成确认待办。已到数只作质量提示。
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => void action()}
        >
          {data ? "刷新关账状态" : "读取关账状态"}
        </Button>
        {data && (
          <>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => setEditing(!editing)}
            >
              {editing ? "取消编辑" : "编辑来源审批"}
            </Button>
            {data.current && (
              <Button
                type="button"
                size="sm"
                disabled={busy}
                onClick={() =>
                  void action("/probe", "POST", {
                    source_revision: data.source_revision,
                    config_revision: data.revision,
                  })
                }
              >
                运行只读探针
              </Button>
            )}
          </>
        )}
      </div>

      {data && <p role="status">{status}</p>}
      {notice && <p role="status">{notice}</p>}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}

      {editing && data && (
        <form
          key={data.revision}
          className="space-y-3 border-l pl-3"
          onSubmit={approve}
        >
          <fieldset className="grid gap-3 sm:grid-cols-2" disabled={busy}>
            {kind === "database" ? (
              <label>
                状态视图
                <select
                  name="view"
                  required
                  defaultValue={config?.view ?? ""}
                  className="block w-full rounded border p-2"
                >
                  <option value="">请选择连接中已选中的视图</option>
                  {data.tables.map((table) => (
                    <option key={table}>{table}</option>
                  ))}
                </select>
              </label>
            ) : (
              <>
                <label>
                  同源 GET 状态路径
                  <Input
                    name="api_path"
                    required
                    defaultValue={config?.api_path ?? ""}
                    placeholder="/status/monthly"
                  />
                </label>
                <label>
                  记录数组路径
                  <Input
                    name="rows_path"
                    defaultValue={config?.rows_path}
                    placeholder="根节点为数组时留空"
                  />
                </label>
              </>
            )}
            {Object.entries(fieldLabels).map(([key, label]) => (
              <label key={key}>
                {label}
                <Input
                  name={key}
                  required
                  maxLength={100}
                  defaultValue={config?.fields[key as keyof typeof fieldLabels]}
                />
              </label>
            ))}
            <label>
              起始年月
              <Input
                name="from_month"
                required
                pattern="[0-9]{6}"
                inputMode="numeric"
                placeholder="202601"
                defaultValue={config?.from_month}
              />
            </label>
            <label>
              负责人账号 ID
              <Input
                name="reviewer"
                maxLength={36}
                defaultValue={data.reviewer ?? ""}
                placeholder="留空登记为当前账号"
              />
            </label>
            <label>
              组织账套
              <Textarea
                name="ledgers"
                required
                placeholder="每行一个组织，例如 华东公司编码=账套A,账套B"
                defaultValue={Object.entries(config?.ledgers ?? {})
                  .map(
                    ([company, ledgers]) => company + "=" + ledgers.join(","),
                  )
                  .join("\n")}
              />
            </label>
            <label>
              来源状态含义
              <Textarea
                name="states"
                required
                placeholder={"例如 C=closed\nO=open"}
                defaultValue={Object.entries(config?.states ?? {})
                  .map(([state, meaning]) => state + "=" + meaning)
                  .join("\n")}
              />
              <span className="text-muted-foreground text-xs">
                {Object.entries(stateLabels)
                  .map(([key, label]) => key + " " + label)
                  .join(" · ")}
              </span>
            </label>
            <label className="flex items-center gap-2">
              <input
                name="scheduled"
                type="checkbox"
                defaultChecked={config?.scheduled}
              />
              启用定时读取与确认待办
            </label>
          </fieldset>
          <Button type="submit" size="sm" disabled={busy}>
            提交状态来源审批
          </Button>
          {config?.enabled && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={withdraw}
            >
              撤回审批
            </Button>
          )}
        </form>
      )}

      {!!data?.items.length && (
        <div className="space-y-2 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr>
                {["组织", "账套", "月份", "批次", "状态", "操作"].map(
                  (label) => (
                    <th key={label} scope="col" className="p-2">
                      {label}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {data.items
                .slice(page * pageSize, (page + 1) * pageSize)
                .map((item) => (
                  <tr
                    key={JSON.stringify([
                      item.company,
                      item.ledger,
                      item.month,
                    ])}
                    className="border-t"
                  >
                    <td className="p-2">{item.company}</td>
                    <td className="p-2">{item.ledger}</td>
                    <td className="p-2">{item.month}</td>
                    <td className="p-2" title={item.changed_at}>
                      {item.batch}
                    </td>
                    <td className="p-2">{item.state}</td>
                    <td className="p-2">
                      {item.can_confirm && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          aria-label={[
                            "确认关账",
                            item.company,
                            item.ledger,
                            item.month,
                          ].join(" ")}
                          disabled={busy}
                          onClick={() =>
                            void action("/confirm", "POST", {
                              source_revision: data.source_revision,
                              config_revision: data.revision,
                              expected_revision: item.revision,
                              company: item.company,
                              ledger: item.ledger,
                              month: item.month,
                            })
                          }
                        >
                          确认关账
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
          {data.items.length > pageSize && (
            <div className="flex items-center gap-2">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={page === 0}
                onClick={() => setPage(page - 1)}
              >
                上一页
              </Button>
              <span>
                {page + 1} / {Math.ceil(data.items.length / pageSize)}
              </span>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={(page + 1) * pageSize >= data.items.length}
                onClick={() => setPage(page + 1)}
              >
                下一页
              </Button>
            </div>
          )}
        </div>
      )}

      {!!data?.impact.assets.length && (
        <details>
          <summary className="cursor-pointer">受影响的工坊资产</summary>
          {data.approved_closed_through !== null && (
            <p className="text-sm">
              已批准组织和账套自起始月连续关账至 {data.approved_closed_through}
            </p>
          )}
          <p className="text-muted-foreground text-sm">
            同步水位前，请按已登记的资产版本在工坊复核、试跑和审批。
          </p>
          <ul className="ml-5 list-disc text-sm">
            {data.impact.assets.map((asset) => (
              <li key={asset.id + "/" + asset.version}>
                {asset.name} · 第{asset.version}版 · 使用截至{" "}
                {asset.closed_through ?? "未设置"}
              </li>
            ))}
          </ul>
          {data.impact.truncated && <p>更多版本可在工坊中查看。</p>}
        </details>
      )}
    </section>
  );
}
