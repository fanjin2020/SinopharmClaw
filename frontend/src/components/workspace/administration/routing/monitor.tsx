"use client";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { directoryApi } from "@/core/organization/directory";

import { failures, tierName } from "./governance";
import { percent, selectStyle, statusNames, versionName } from "./types";

interface Snapshot {
  total: number;
  active: string;
  measured: number;
  mean_ms: number | null;
  p95_ms: number | null;
  inherited: number;
  corrected: number;
  validation_accuracy: number | null;
  validation_count: number;
  states: Record<string, number>;
  tiers: Record<string, number>;
  failures: Record<string, number>;
  versions: Record<string, number>;
}

function Distribution({
  title,
  values,
  describe,
}: {
  title: string;
  values: Record<string, number>;
  describe: (key: string) => string;
}) {
  const rows = Object.entries(values).sort((a, b) => b[1] - a[1]);
  const total = rows.reduce((sum, [, count]) => sum + count, 0);
  return (
    <section className="rounded-xl border p-4">
      <h3 className="mb-4 font-medium">{title}</h3>
      {rows.length === 0 && (
        <p className="text-muted-foreground text-sm">暂无记录</p>
      )}
      <div className="space-y-3">
        {rows.map(([name, count]) => (
          <div key={name}>
            <div className="mb-1 flex items-baseline justify-between gap-2 text-sm">
              <span>{describe(name)}</span>
              <span className="tabular-nums">{count} 次</span>
            </div>
            <div
              className="bg-muted h-1.5 overflow-hidden rounded-full"
              aria-hidden="true"
            >
              <div
                className="h-full rounded-full bg-teal-600 dark:bg-teal-400"
                style={{ width: total ? percent(count / total) : "0%" }}
              />
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

export function Monitor() {
  const [hours, change] = useState(24);
  const [revision, reload] = useState(0);
  const [data, set] = useState<Snapshot>();
  const [error, fail] = useState("");
  useEffect(() => {
    const stop = new AbortController();
    void directoryApi<Snapshot>(
      "dispatch/metrics?hours=" + hours,
      "GET",
      undefined,
      stop.signal,
    )
      .then((result) => {
        if (!stop.signal.aborted) set(result);
      })
      .catch((e: unknown) => {
        if (!stop.signal.aborted)
          fail(e instanceof Error ? e.message : "统计暂不可用");
      });
    return () => stop.abort();
  }, [hours, revision]);
  function refresh() {
    set(undefined);
    fail("");
    reload((n) => n + 1);
  }
  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">调度效果与运行质量</h2>
        <div className="flex items-center gap-2">
          <select
            aria-label="统计时段"
            className={selectStyle}
            value={hours}
            onChange={(e) => {
              change(Number(e.target.value));
              refresh();
            }}
          >
            <option value={24}>最近 24 小时</option>
            <option value={168}>最近 7 天</option>
            <option value={720}>最近 30 天</option>
          </select>
          <Button variant="outline" size="sm" onClick={refresh}>
            刷新统计
          </Button>
        </div>
      </div>
      {error ? (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      ) : !data ? (
        <p role="status">正在加载统计…</p>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            {[
              [
                "实际调度",
                data.total + " 次",
                "继承上文 " + data.inherited + " 次",
              ],
              [
                "独立验证准确率",
                data.validation_accuracy === null
                  ? "暂无验证题"
                  : percent(data.validation_accuracy),
                versionName(data.active) +
                  " · " +
                  data.validation_count +
                  " 题",
              ],
              [
                "调度耗时 P95",
                data.p95_ms === null ? "暂无耗时" : data.p95_ms + " ms",
                data.mean_ms === null
                  ? "未记录耗时"
                  : "平均 " + data.mean_ms + " ms · " + data.measured + " 次",
              ],
              [
                "已送审纠错",
                data.corrected + " 条",
                "审核通过后才参与训练或验证",
              ],
            ].map(([title, value, subtitle]) => (
              <div className="rounded-xl border p-4" key={title}>
                <div className="text-muted-foreground text-sm">{title}</div>
                <strong className="my-2 block text-xl tabular-nums">
                  {value}
                </strong>
                <p className="text-muted-foreground text-xs">{subtitle}</p>
              </div>
            ))}
          </div>
          <p className="text-muted-foreground text-xs">
            验证准确率仅使用当前版本的独立验证题。线上请求未经标注，无法据此判断回答正确率。这里按系统调度记录统计，不包含独立旁路进程。
          </p>
          <div className="grid gap-4 md:grid-cols-2">
            <Distribution
              title="调度结果"
              values={data.states}
              describe={(s) => statusNames[s] ?? s}
            />
            <Distribution
              title="错误原因"
              values={data.failures}
              describe={(s) => failures[s] ?? s}
            />
            <Distribution
              title="选择路径"
              values={data.tiers}
              describe={tierName}
            />
            <Distribution
              title="模型使用量"
              values={data.versions}
              describe={versionName}
            />
          </div>
        </>
      )}
    </section>
  );
}
