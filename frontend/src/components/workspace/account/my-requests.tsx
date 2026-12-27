"use client";

import { useMutation, useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { gatewayFetch } from "@/core/api/gateway-request";

const states = {
  offered: "尚未获此项权限，可向管理员申请。",
  pending: "已提交，等待有授权资格的管理员审批。",
  rejected: "申请未通过，请联系系统管理员。",
  withdrawn: "该申请项已撤回。",
  approved: "此项预检通过，请自行返回原会话确认是否重试。其他权限另行检查。",
  limited: "使用权已批准，原计划仍未通过预检。请联系系统管理员。",
  unavailable: "申请条件已变化，请联系系统管理员重新核对。",
};

type Ticket = {
  id: string;
  label: string;
  status: keyof typeof states;
  kind?: "role" | "department";
  include_descendants?: boolean;
  valid_until?: string;
};

export function MyRequests({ viewer }: { viewer: string }) {
  const list = useQuery({
    queryKey: ["my-access-requests", viewer],
    retry: false,
    gcTime: 0,
    queryFn: async ({ signal }) => {
      const response = await gatewayFetch("/api/v1/access-requests", {
        signal,
      });
      if (!response.ok) throw new Error("读取申请失败");
      return (await response.json()) as Ticket[];
    },
  });
  const submit = useMutation({
    mutationFn: async (key: string) => {
      const response = await gatewayFetch(
        "/api/v1/access-requests/{key}",
        { method: "POST" },
        { key },
      );
      if (!response.ok) throw new Error("提交失败");
    },
    onSuccess: async () => {
      await list.refetch();
    },
  });

  return (
    <section className="space-y-3 text-sm">
      <p>
        智能体使用权、业务角色和部门数据范围分别申请、分别审批。未列出的项目请联系管理员。
      </p>
      <Button variant="outline" size="sm" onClick={() => void list.refetch()}>
        刷新进度
      </Button>
      {submit.isError && <p role="alert">提交失败，请刷新后核对。</p>}
      {list.isError ? (
        <p role="alert">无法读取本人的申请。</p>
      ) : list.isPending ? (
        <p>正在读取…</p>
      ) : !list.data.length ? (
        <p>暂无可申请项，请联系系统管理员开放申请目录。</p>
      ) : (
        list.data.map((item) => (
          <div key={item.id} className="space-y-2 border-t pt-3">
            <strong>{item.label}</strong>
            <p>
              {item.kind === "department"
                ? `部门范围 · ${item.include_descendants ? "含全部下级" : "仅本部门"} · ${item.valid_until ? "至 " + item.valid_until : "未设截止日"}`
                : item.kind === "role"
                  ? "应用业务角色"
                  : "智能体使用权"}
            </p>
            <p className="text-muted-foreground break-all">
              申请编号　{item.id}
            </p>
            <p>{states[item.status]}</p>
            {item.status === "offered" && (
              <Button
                size="sm"
                disabled={submit.isPending}
                onClick={() => submit.mutate(item.id)}
              >
                提交申请
              </Button>
            )}
          </div>
        ))
      )}
    </section>
  );
}
