"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { SourcePath } from "@/core/api/business-routes";
import { directoryApi } from "@/core/organization/directory";

interface OrgNode {
  id: string;
  code: string;
  name: string;
  parent_id?: string | null;
  has_children?: boolean;
}

interface Options {
  metrics: { name: string }[];
  companies: OrgNode[];
  dimensions: { table: string; field: string; label: string }[];
  drill: boolean;
}

interface Results {
  data: {
    company: string;
    group: string;
    period: string;
    value: string | null;
    baseline_period: string;
    baseline: string | null;
    change: string | null;
  }[];
  unit: string;
  export_allowed: boolean;
}

const selector = "bg-background block w-full rounded border p-2";

export function BreakdownPreview({ path }: { path: SourcePath }) {
  const url = `${path}/breakdowns` as const;
  const [options, setOptions] = useState<Options>();
  const [companies, setCompanies] = useState<string[]>([]);
  const [dimension, setDimension] = useState("month");
  const [departments, setDepartments] = useState<OrgNode[]>();
  const [selectedDept, setSelectedDept] = useState("");
  const [treeMode, setTreeMode] = useState(false);
  const [deptTrail, setDeptTrail] = useState<OrgNode[]>([]);
  const [results, setResults] = useState<Results>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function request(task: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "查询失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  function loadDepartment(company: string, parent?: string) {
    setDepartments(undefined);
    setSelectedDept("");
    return request(async () => {
      const qs: `?${string}` = `?company=${encodeURIComponent(company)}${parent ? "&parent=" + encodeURIComponent(parent) : ""}`;
      const data = await directoryApi<{
        departments: OrgNode[];
        tree_mode?: boolean;
      }>(`${url}${qs}`);
      setDepartments(data.departments);
      setTreeMode(!!data.tree_mode);
      if (!parent) setDeptTrail([]);
    });
  }

  function run(form: HTMLFormElement, download: boolean) {
    const data = new FormData(form);
    const field = options?.dimensions[Number(dimension)];
    const body = {
      metric: data.get("metric"),
      start: Number(data.get("start")),
      end: Number(data.get("end")),
      comparison: data.get("comparison"),
      companies,
      dimension_table: field?.table ?? "",
      dimension_field: field?.field ?? "",
      department: dimension === "department" ? data.get("department") : "",
      export: download,
    };
    if (!download) setResults(undefined);
    return request(async () => {
      if (!download) {
        setResults(await directoryApi<Results>(url, "POST", body));
        return;
      }
      const { csv } = await directoryApi<{ csv: string }>(url, "POST", body);
      const href = URL.createObjectURL(
        new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }),
      );
      const link = document.createElement("a");
      link.href = href;
      link.download = "二维指标.csv";
      link.click();
      setTimeout(() => URL.revokeObjectURL(href), 1000);
    });
  }

  return (
    <section className="space-y-3 rounded-xl border p-4">
      <h3 className="font-semibold">二维指标与部门下钻</h3>
      {!options ? (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() =>
            void request(async () =>
              setOptions(await directoryApi<Options>(url)),
            )
          }
        >
          读取已授权组合
        </Button>
      ) : !options.metrics.length ? (
        <p className="text-muted-foreground">当前账号暂无可按月试算的指标。</p>
      ) : (
        <form
          className="space-y-3"
          onChange={() => {
            setResults(undefined);
            setError("");
          }}
          onSubmit={(event) => {
            event.preventDefault();
            void run(
              event.currentTarget,
              event.nativeEvent.submitter?.getAttribute("data-purpose") ===
                "export",
            );
          }}
        >
          <fieldset
            className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3"
            disabled={busy}
          >
            <label>
              指标
              <select name="metric" className={selector}>
                {options.metrics.map(({ name }) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </label>
            <label>
              查询方式
              <select
                className={selector}
                value={dimension}
                onChange={(event) => {
                  const selected = event.target.value;
                  setDimension(selected);
                  if (selected === "department" && companies.length === 1)
                    void loadDepartment(companies[0]!);
                }}
              >
                <option value="month">公司 × 月份</option>
                {options.dimensions.map(({ table, field, label }, index) => (
                  <option key={JSON.stringify([table, field])} value={index}>
                    公司 × {label}
                  </option>
                ))}
                {options.drill && (
                  <option value="department">公司 → 部门</option>
                )}
              </select>
            </label>
            <label>
              公司（选至多 12 家）
              <select
                className={selector}
                multiple
                value={companies}
                size={Math.min(4, options.companies.length)}
                onChange={(event) => {
                  const selected = Array.from(
                    event.currentTarget.selectedOptions,
                    (item) => item.value,
                  );
                  setCompanies(selected);
                  setDepartments(undefined);
                  if (dimension === "department" && selected.length === 1)
                    void loadDepartment(selected[0]!);
                }}
              >
                {options.companies.map(({ id, code, name }) => (
                  <option key={id} value={id}>
                    {name}（{code}）
                  </option>
                ))}
              </select>
              <span className="text-muted-foreground text-xs">
                留空查询授权范围内全部公司，仍适用数量上限。
              </span>
            </label>
            {dimension === "department" && (
              <div className="space-y-1">
                <label className="block">
                  部门（限一家公司的当前授权
                  {treeMode ? " · 组织树逐级展开" : ""}）
                  <select
                    name="department"
                    className={selector}
                    required
                    value={selectedDept}
                    onChange={(event) => setSelectedDept(event.target.value)}
                    disabled={companies.length !== 1 || !departments?.length}
                  >
                    <option value="">
                      {departments?.length ? "请选择部门" : "暂无可选部门"}
                    </option>
                    {departments?.map(({ id, code, name, has_children }) => (
                      <option key={id} value={id}>
                        {name}（{code}）{has_children ? " ▸" : ""}
                      </option>
                    ))}
                  </select>
                </label>
                {companies.length === 1 &&
                  (deptTrail.length > 0 ||
                    departments?.some((d) => d.has_children)) && (
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      {deptTrail.length > 0 && (
                        <>
                          <span className="text-muted-foreground">
                            路径：{deptTrail.map((n) => n.name).join(" / ")}
                          </span>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            onClick={() => {
                              const nextTrail = deptTrail.slice(0, -1);
                              setDeptTrail(nextTrail);
                              const prevParent = nextTrail.at(-1)?.id;
                              void loadDepartment(companies[0]!, prevParent);
                            }}
                          >
                            返回上级
                          </Button>
                        </>
                      )}
                      {(() => {
                        const picked = departments?.find(
                          (d) => d.id === selectedDept && d.has_children,
                        );
                        if (!picked) return null;
                        return (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={busy}
                            onClick={() => {
                              setDeptTrail((prev) => [...prev, picked]);
                              void loadDepartment(companies[0]!, picked.id);
                            }}
                          >
                            展开「{picked.name}」下级部门
                          </Button>
                        );
                      })()}
                    </div>
                  )}
              </div>
            )}
            <label>
              起始月份
              <Input
                name="start"
                inputMode="numeric"
                pattern="[0-9]{6}"
                placeholder="YYYYMM"
                required
              />
            </label>
            <label>
              截止月份
              <Input
                name="end"
                inputMode="numeric"
                pattern="[0-9]{6}"
                placeholder="YYYYMM"
                required
              />
            </label>
            <label>
              比较
              <select name="comparison" className={selector}>
                <option value="">无</option>
                <option>同比</option>
                <option>环比</option>
              </select>
            </label>
          </fieldset>
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={
                busy ||
                companies.length > 12 ||
                (dimension === "department" && !departments?.length)
              }
            >
              试算
            </Button>
            {results?.export_allowed && (
              <Button
                size="sm"
                variant="outline"
                data-purpose="export"
                disabled={busy}
              >
                复核并导出 CSV
              </Button>
            )}
          </div>
        </form>
      )}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {results &&
        (results.data.length ? (
          <div className="max-h-96 overflow-auto rounded border">
            <table className="w-full text-sm">
              <thead className="bg-muted text-left">
                <tr>
                  {[
                    "公司编码",
                    "分组",
                    "月份",
                    `结果${results.unit ? `（${results.unit}）` : ""}`,
                    "基期",
                    "基期值",
                    "变化率",
                  ].map((head) => (
                    <th className="p-2" key={head}>
                      {head}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {results.data.map((item, i) => (
                  <tr
                    className="border-t"
                    key={JSON.stringify([
                      item.company,
                      item.group,
                      item.period,
                      i,
                    ])}
                  >
                    <td className="p-2">{item.company}</td>
                    <td className="p-2">{item.group}</td>
                    <td className="p-2">{item.period}</td>
                    <td className="p-2">{item.value ?? "不可计算"}</td>
                    <td className="p-2">{item.baseline_period}</td>
                    <td className="p-2">
                      {item.baseline_period
                        ? (item.baseline ?? "不可计算")
                        : ""}
                    </td>
                    <td className="p-2">
                      {item.change === null ? "" : `${item.change}%`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-muted-foreground">没有可披露的结果。</p>
        ))}
    </section>
  );
}
