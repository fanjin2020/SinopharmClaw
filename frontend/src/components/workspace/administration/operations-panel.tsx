"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { directoryApi } from "@/core/organization/directory";

const count = z.number().int().nonnegative();
const metrics = z.object({
  window_seconds: count,
  requests: count,
  errors: count,
  active: count,
  samples: count,
  p95_ms: count.nullable(),
  alerts: z.array(z.string()),
});

export function OperationsPanel({ viewer }: { viewer: string }) {
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["operations-metrics", viewer],
    gcTime: 0,
    enabled: open,
    refetchInterval: open ? 30000 : false,
    queryFn: async ({ signal }) =>
      metrics.parse(
        await directoryApi<unknown>(
          "operations/metrics",
          "GET",
          undefined,
          signal,
        ),
      ),
  });
  const data = query.data;
  return (
    <section className="space-y-3 rounded-xl border p-4">
      <div className="flex items-center justify-between gap-3">
        <h2 className="font-medium">网关运行监控</h2>
        <Button
          type="button"
          variant="outline"
          size="sm"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? "收起" : "查看运行情况"}
        </Button>
      </div>
      {open &&
        (query.isError ? (
          <p role="alert">指标读取失败，请核对管理员权限或稍后重试。</p>
        ) : !data ? (
          <p>正在读取网关指标…</p>
        ) : (
          <>
            <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {[
                ["已完成请求", data.requests],
                ["进行中", data.active],
                [
                  "服务端错误",
                  data.requests
                    ? data.errors +
                      " 次（" +
                      ((100 * data.errors) / data.requests).toFixed(1) +
                      "%）"
                    : "暂无样本",
                ],
                [
                  "首响应 P95",
                  data.p95_ms === null ? "暂无样本" : data.p95_ms + " 毫秒",
                ],
              ].map(([label, value]) => (
                <div key={label} className="bg-muted rounded-lg p-3">
                  <dt className="text-muted-foreground text-sm">{label}</dt>
                  <dd className="mt-1 font-medium tabular-nums">{value}</dd>
                </div>
              ))}
            </dl>
            {data.alerts.length > 0 && (
              <p role="alert" className="text-destructive">
                {data.alerts.join("、")}
              </p>
            )}
            <p className="text-muted-foreground text-xs">
              当前网关进程最近 {data.window_seconds / 60} 分钟，每 30
              秒刷新。首响应统计 {data.samples} 个样本。请求满 20
              次后，服务端错误率达到 5% 或首响应 P95 达到 3 秒会告警。
            </p>
          </>
        ))}
    </section>
  );
}
