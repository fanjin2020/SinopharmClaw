"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import { selectStyle } from "./intelligence-types";

interface Company {
  code: string;
  name: string;
  company_allowed: boolean;
  departments?: { id: string; code: string; name: string }[];
}

interface Point {
  month: number;
  value: string | null;
  provisional?: boolean;
  baseline_month?: number;
  baseline_value?: string | null;
  baseline_provisional?: boolean;
  change_pct?: string | null;
}

interface Outcome {
  metric: string;
  unit: string;
  revision: number | null;
  formula: string;
  mode: string;
  points: Point[];
  evidence: {
    label: string;
    source: string;
    metric: string;
    signature: string;
  }[];
}

const unavailable = "缺数、披露受限或无法计算";

function MonthChart({ points }: { points: Point[] }) {
  const values = points.flatMap(({ value, provisional }) =>
    value === null || provisional ? [] : [Number(value)],
  );
  if (!values.length) return null;
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const range = high - low || 1;
  const zero = (100 * -low) / range;
  return (
    <div className="overflow-x-auto" aria-hidden="true">
      <div
        className="grid min-w-[32rem] gap-2"
        style={{
          gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))`,
        }}
      >
        {points.map(({ month, value, provisional }) => {
          const position = (100 * (Number(value) - low)) / range;
          return (
            <div key={month} className="text-center text-xs">
              <div className="bg-muted/40 relative mb-1 h-28 overflow-hidden rounded">
                <i
                  className="border-muted-foreground/40 absolute inset-x-0 border-b"
                  style={{ bottom: `${zero}%` }}
                />
                {value !== null && !provisional && (
                  <i
                    className="bg-primary absolute inset-x-1/4 min-h-0.5 rounded-sm"
                    style={{
                      bottom: `${Math.min(zero, position)}%`,
                      height: `${Math.abs(position - zero)}%`,
                    }}
                  />
                )}
              </div>
              {month}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function PublishedJointPreview({
  path,
}: {
  path: `applications/${string}/joint/${string}`;
}) {
  const url = `${path}/preview/monthly` as const;
  const [companies, setCompanies] = useState<Company[]>();
  const [company, setCompany] = useState("");
  const [result, setResult] = useState<Outcome>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selected = companies?.find((item) => item.code === company);

  async function run(form?: HTMLFormElement) {
    setBusy(true);
    setError("");
    setResult(undefined);
    try {
      if (!form) {
        const data = await directoryApi<{ companies: Company[] }>(url);
        setCompanies(data.companies);
        setCompany(data.companies[0]?.code ?? "");
        return;
      }
      const fields = new FormData(form);
      const department = fields.get("department");
      setResult(
        await directoryApi<Outcome>(url, "POST", {
          company_code: fields.get("company"),
          department_id: department === "" ? null : department,
          start: Number(fields.get("start")),
          end: Number(fields.get("end")),
          mode: fields.get("mode"),
        }),
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "联合指标试算失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 rounded-lg border p-3">
      <h4 className="font-medium">月序列真数试算</h4>
      {!companies ? (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => void run()}
        >
          读取本人可选范围
        </Button>
      ) : companies.length === 0 ? (
        <p className="text-muted-foreground">
          当前账号无可选法人或已审核的部门范围。
        </p>
      ) : (
        <form
          className="space-y-3"
          onChange={() => {
            setResult(undefined);
            setError("");
          }}
          onSubmit={(event) => {
            event.preventDefault();
            void run(event.currentTarget);
          }}
        >
          <fieldset
            className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5"
            disabled={busy}
          >
            <label>
              法人
              <select
                className={selectStyle}
                name="company"
                value={company}
                onChange={(event) => setCompany(event.target.value)}
              >
                {companies.map(({ code, name }) => (
                  <option key={code} value={code}>
                    {name} · {code}
                  </option>
                ))}
              </select>
            </label>
            <label>
              组织范围
              <select key={company} className={selectStyle} name="department">
                {selected?.company_allowed && (
                  <option value="">完整法人</option>
                )}
                {selected?.departments?.map(({ id, code, name }) => (
                  <option key={id} value={id}>
                    {name} · {code} · {id.slice(0, 8)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              起始年月
              <Input
                required
                name="start"
                inputMode="numeric"
                pattern="[0-9]{6}"
                placeholder="202601"
              />
            </label>
            <label>
              截止年月
              <Input
                required
                name="end"
                inputMode="numeric"
                pattern="[0-9]{6}"
                placeholder="202612"
              />
            </label>
            <label>
              时间对比
              <select className={selectStyle} name="mode">
                {["普通", "同比", "环比"].map((mode) => (
                  <option key={mode}>{mode}</option>
                ))}
              </select>
            </label>
          </fieldset>
          <p className="text-muted-foreground text-xs">每次最多十二个月。</p>
          <Button type="submit" size="sm" disabled={busy}>
            {busy ? "试算中" : "执行真数试算"}
          </Button>
        </form>
      )}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {result && (
        <section className="space-y-3" aria-live="polite">
          <h5 className="font-medium">
            {result.metric} {result.unit && `（${result.unit}）`}
            {result.revision !== null && ` · 发布版 v${result.revision}`}
          </h5>
          <MonthChart points={result.points} />
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b">
                  <th scope="col" className="p-2">
                    月份
                  </th>
                  <th scope="col" className="p-2">
                    结果
                  </th>
                  {result.mode !== "普通" && (
                    <>
                      <th scope="col" className="p-2">
                        基期
                      </th>
                      <th scope="col" className="p-2">
                        基期值
                      </th>
                      <th scope="col" className="p-2">
                        {result.mode}变化
                      </th>
                    </>
                  )}
                </tr>
              </thead>
              <tbody>
                {result.points.map((point) => (
                  <tr key={point.month} className="border-b">
                    <th scope="row" className="p-2 font-normal">
                      {point.month}
                    </th>
                    <td className="p-2 tabular-nums">
                      {point.value ?? unavailable}
                      {point.provisional && (
                        <span className="text-muted-foreground">
                          {" "}
                          · 完整性未确认
                        </span>
                      )}
                    </td>
                    {point.baseline_month !== undefined && (
                      <>
                        <td className="p-2">{point.baseline_month}</td>
                        <td className="p-2 tabular-nums">
                          {point.baseline_value ?? unavailable}
                          {point.baseline_provisional && (
                            <span className="text-muted-foreground">
                              {" "}
                              · 完整性未确认
                            </span>
                          )}
                        </td>
                        <td className="p-2 tabular-nums">
                          {point.change_pct == null
                            ? "无可比基期"
                            : point.change_pct + "%"}
                        </td>
                      </>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <details>
            <summary>来源与发布口径</summary>
            <p className="px-2 pt-2 font-mono text-sm">{result.formula}</p>
            <ul className="space-y-1 p-2 text-sm">
              {result.evidence.map((item) => (
                <li key={item.label}>
                  {item.label} · {item.source} · {item.metric} ·{" "}
                  <code title={item.signature}>
                    {item.signature.slice(0, 12)}
                  </code>
                </li>
              ))}
            </ul>
          </details>
        </section>
      )}
    </section>
  );
}
