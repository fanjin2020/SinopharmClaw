"use client";

import { useQuery } from "@tanstack/react-query";
import { z } from "zod";

import { directoryApi } from "@/core/organization/directory";

const count = z.number().int().nonnegative();
function duration(value?: number | null) {
  return value == null ? "暂无样本" : value + " 毫秒";
}
const metrics = z.object({
  window_seconds: count,
  requests: count,
  errors: count,
  active: count,
  samples: count,
  p95_ms: count.nullable(),
  total_p95_ms: count.nullish(),
  client_errors: count.optional(),
  rate_limited: count.optional(),
  queries: count.optional(),
  query_errors: count.optional(),
  query_timeouts: count.optional(),
  query_avg_ms: count.nullish(),
  decisions: count.optional(),
  matched: count.optional(),
  decision_avg_ms: count.nullish(),
  alerts: z.array(z.string()),
});

export function OperationsPanel({ viewer }: { viewer: string }) {
  const query = useQuery({
    queryKey: ["operations-metrics", viewer],
    gcTime: 0,
    refetchInterval: 30000,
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
      <h2 className="font-medium">网关运行监控</h2>
      {query.isError ? (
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
              ["首响应 P95", duration(data.p95_ms)],
              ["完整响应 P95", duration(data.total_p95_ms)],
              ["客户端错误（4xx）", data.client_errors ?? "暂无样本"],
              ["限流（429）", data.rate_limited ?? "暂无样本"],
              ["业务查询", data.queries ?? "暂无样本"],
              ["查询异常（含超时）", data.query_errors ?? "暂无样本"],
              ["查询超时", data.query_timeouts ?? "暂无样本"],
              ["查询平均耗时", duration(data.query_avg_ms)],
              ["调度次数", data.decisions ?? "暂无样本"],
              [
                "调度命中率",
                data.decisions && data.matched != null
                  ? ((100 * data.matched) / data.decisions).toFixed(1) + "%"
                  : "暂无样本",
              ],
              ["调度平均耗时", duration(data.decision_avg_ms)],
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
      )}
    </section>
  );
}
