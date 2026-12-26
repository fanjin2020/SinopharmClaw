"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import { firstPage, Pager, ReviewFilter } from "../review-paging";

type Entry = {
  delivery_id: string;
  attempts: number;
  first_failure_at: number | null;
  error_kind: string | null;
  isolated_at: number | null;
  available_at: number;
};
type Summary = {
  enabled: boolean;
  service_running: boolean;
  writable: boolean;
  worker_seen?: number;
  worker_online?: boolean;
  pending?: number;
  oldest_seconds?: number;
  isolated?: number;
  matched?: number;
  items?: Entry[];
};

const kinds: Record<string, string> = {
  admission: "接纳失败",
  timeout: "处理超时",
  disabled: "通道已停用",
  manual: "人工隔离",
  lease_expired: "租约到期",
};
const time = (value?: number | null) =>
  value ? new Date(value * 1000).toLocaleString() : "暂无";

export function DeliveryPanel({ viewer }: { viewer: string }) {
  const [id, setId] = useState("");
  const [pending, setPending] = useState(false);
  const [filter, setFilter] = useState(firstPage);
  const params = new URLSearchParams({
    page: String(filter.page),
    state: filter.state || "all",
    search: filter.search,
  });
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ["channel-deliveries", viewer, filter],
    queryFn: ({ signal }) =>
      directoryApi<Summary>(
        `channel-deliveries?${params}`,
        "GET",
        undefined,
        signal,
      ),
    gcTime: 0,
    retry: false,
  });
  async function act(action: "retry" | "isolate" | "clear") {
    const delivery_id = id.trim();
    if (!delivery_id || pending) return;
    const confirmation =
      action === "clear"
        ? window.prompt("清除载荷后无法再次投递。请再次输入交付编号确认。")
        : "";
    if (action === "clear" && confirmation !== delivery_id) return;
    if (
      action !== "clear" &&
      !window.confirm(
        (action === "retry" ? "重新投递已隔离回调 " : "隔离未完成回调 ") +
          delivery_id +
          "？",
      )
    )
      return;
    setPending(true);
    try {
      await directoryApi("channel-deliveries", "POST", {
        action,
        delivery_id,
        confirmation,
      });
      toast.success("已更新回调状态");
      setId("");
      await refetch();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "处置失败，请刷新后重试",
      );
    } finally {
      setPending(false);
    }
  }
  return (
    <details className="rounded-xl border p-4">
      <summary className="cursor-pointer font-medium">
        GitHub 回调与消费进程
      </summary>
      <div className="mt-3 space-y-3 text-sm">
        <Button
          type="button"
          variant="outline"
          disabled={isFetching}
          onClick={() => void refetch()}
        >
          刷新回调状态
        </Button>
        {isError && (
          <p role="alert">回调状态读取失败，请检查服务和数据库迁移。</p>
        )}
        {data && (
          <>
            <p>
              通道服务{data.service_running ? "已启动" : "未启动"} · GitHub{" "}
              {data.enabled ? "已启用" : "未启用"} · 收件箱
              {data.writable ? "可写" : "不可用，请核对 SQL 存储和迁移"}
            </p>
            {data.writable && (
              <>
                <p>
                  Worker{" "}
                  {data.worker_online
                    ? "在线"
                    : data.enabled
                      ? "心跳缺失或过期"
                      : "未启用消费"}{" "}
                  · 最近心跳 {time(data.worker_seen)} · 待处理 {data.pending} 条
                  · 最长等待 {data.oldest_seconds} 秒 · 已隔离 {data.isolated}{" "}
                  条
                </p>
                <p className="text-muted-foreground">
                  最多显示 50 条，优先显示已隔离记录。失败 6 次后自动隔离，隔离
                  7 天后清除载荷。重新投递和清理前须先隔离。
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <Input
                    aria-label="交付编号"
                    placeholder="输入或点选交付编号"
                    maxLength={128}
                    className="w-80"
                    value={id}
                    onChange={(e) => setId(e.target.value)}
                  />
                  <Button
                    variant="outline"
                    disabled={!id.trim() || pending}
                    onClick={() => void act("isolate")}
                  >
                    隔离
                  </Button>
                  <Button
                    disabled={!id.trim() || pending}
                    onClick={() => void act("retry")}
                  >
                    重新投递
                  </Button>
                  <Button
                    variant="destructive"
                    disabled={!id.trim() || pending}
                    onClick={() => void act("clear")}
                  >
                    清除载荷
                  </Button>
                </div>
                <ReviewFilter
                  value={filter}
                  change={setFilter}
                  states={{ pending: "待处理", isolated: "已隔离" }}
                  placeholder="检索交付编号"
                />
                <Pager
                  label="交付记录"
                  page={filter.page}
                  count={data.matched ?? 0}
                  size={50}
                  change={(page) => setFilter({ ...filter, page })}
                />
                {data.items?.map((row) => (
                  <div key={row.delivery_id} className="border-t pt-2">
                    <button
                      className="break-all underline"
                      onClick={() => setId(row.delivery_id)}
                    >
                      {row.delivery_id}
                    </button>{" "}
                    · 尝试 {row.attempts} 次 ·{" "}
                    {row.error_kind
                      ? (kinds[row.error_kind] ?? "其他失败")
                      : "等待处理"}{" "}
                    · 首次失败 {time(row.first_failure_at)} ·{" "}
                    {row.isolated_at
                      ? "隔离于 " + time(row.isolated_at)
                      : "可再次领取 " + time(row.available_at)}
                  </div>
                ))}
              </>
            )}
          </>
        )}
      </div>
    </details>
  );
}
