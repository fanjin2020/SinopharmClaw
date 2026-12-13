"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { directoryApi } from "@/core/organization/directory";

type Scope = {
  active: boolean;
  partial: boolean;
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
  const query = useQuery({
    queryKey: ["effective", viewer, uid],
    enabled: open,
    refetchOnMount: "always",
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Scope>("effective/" + uid, "GET", undefined, signal),
  });
  const result = query.data;
  return (
    <>
      <Button variant="outline" onClick={() => toggle(true)}>
        有效权限
      </Button>
      <Dialog open={open} onOpenChange={toggle}>
        <DialogContent className="max-h-[82dvh] overflow-y-auto sm:max-w-2xl">
          <DialogTitle>有效权限 · {account}</DialogTitle>
          <DialogDescription>
            显示当前生效的授权路径。公司决定查询范围，智能体名单只决定使用资格。
          </DialogDescription>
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
                  仅显示你管理范围内的公司、应用及智能体。
                </p>
              )}
              <details>
                <summary className="cursor-pointer">
                  公司范围 · {result.companies.length} 家
                </summary>
                {result.companies.map((c) => (
                  <div key={c.code + c.name} className="p-1 text-sm">
                    {c.code} · {c.name}
                  </div>
                ))}
              </details>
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
