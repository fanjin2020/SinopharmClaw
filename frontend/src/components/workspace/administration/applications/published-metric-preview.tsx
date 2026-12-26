"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { SourcePath } from "@/core/api/business-routes";
import { directoryApi } from "@/core/organization/directory";

interface Options {
  metrics: { name: string }[];
  companies: { name: string; code: string }[];
}

export function PublishedMetricPreview({ path }: { path: SourcePath }) {
  const [options, setOptions] = useState<Options>();
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState("普通");
  const cumulative = ["财年累计", "QTD", "LTM"].includes(mode);
  const url = `${path}/metric-preview` as const;

  async function run(form?: HTMLFormElement) {
    setBusy(true);
    setError("");
    setResult("");
    try {
      if (!form) {
        setOptions(await directoryApi<Options>(url));
        return;
      }
      const data = new FormData(form);
      const metric = data.get("metric");
      const company = data.get("company");
      if (
        typeof metric !== "string" ||
        typeof company !== "string" ||
        typeof mode !== "string"
      ) {
        throw new Error("请重新选择指标、公司和期间口径。");
      }
      const { answer } = await directoryApi<{ answer: string }>(url, "POST", {
        metric,
        company_code: company || null,
        start: cumulative ? null : Number(data.get("start")),
        end: Number(data.get("end")),
        mode,
        comparison: data.get("comparison") ?? "",
        group: data.get("group") === "on" ? "公司" : "",
        monthly: data.get("monthly") === "on",
        closed_only: data.get("closed") === "on",
      });
      setResult(answer);
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : "试算失败，请核对权限及连接。",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 rounded-xl border p-4">
      <h3 className="font-semibold">已发布指标真数试算</h3>
      <p className="text-muted-foreground">
        按本人权限试算已发布指标。财年累计、QTD 和 LTM
        按应用财历与截止月确定区间。
      </p>
      {!options ? (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => void run()}
        >
          读取本人可用指标
        </Button>
      ) : options.metrics.length === 0 ? (
        <p>当前账号暂无可试算指标。</p>
      ) : (
        <form
          className="space-y-3"
          onChange={() => {
            setResult("");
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
              指标
              <select
                name="metric"
                className="block w-full rounded border p-2"
                required
              >
                {options.metrics.map(({ name }) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              公司
              <select
                name="company"
                className="block w-full rounded border p-2"
              >
                <option value="">本人授权范围</option>
                {options.companies.map(({ code, name }) => (
                  <option key={code} value={code}>
                    {name} · {code}
                  </option>
                ))}
              </select>
            </label>
            {!cumulative && (
              <label>
                起始年月
                <Input
                  required
                  name="start"
                  pattern="[0-9]{6}"
                  inputMode="numeric"
                  placeholder="202601"
                />
              </label>
            )}
            <label>
              截止年月
              <Input
                required
                name="end"
                pattern="[0-9]{6}"
                inputMode="numeric"
                placeholder="202606"
              />
            </label>
            <label>
              期间口径
              <select
                name="mode"
                className="block w-full rounded border p-2"
                value={mode}
                onChange={(e) => setMode(e.target.value)}
              >
                {["普通", "同比", "环比", "财年累计", "QTD", "LTM"].map(
                  (mode) => (
                    <option key={mode}>{mode}</option>
                  ),
                )}
              </select>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" name="closed" />
              仅使用已关账期间
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" name="monthly" />
              逐月统计
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" name="group" />
              按公司分组
            </label>
            {cumulative && (
              <label>
                比较口径
                <select
                  name="comparison"
                  className="block w-full rounded border p-2"
                >
                  <option value="">仅当前期间</option>
                  <option value="同比">同比</option>
                  <option value="环比">环比</option>
                </select>
              </label>
            )}
          </fieldset>
          <Button type="submit" size="sm" disabled={busy}>
            执行真数试算
          </Button>
        </form>
      )}
      {result && (
        <pre className="bg-muted max-h-80 overflow-auto rounded p-3 whitespace-pre-wrap">
          {result}
        </pre>
      )}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
    </section>
  );
}
