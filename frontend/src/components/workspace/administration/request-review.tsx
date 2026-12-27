"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

const states = {
  offered: "已开放",
  pending: "待审批",
  rejected: "已拒绝",
  withdrawn: "已撤回",
  approved: "已批准",
};

type Ticket = {
  id: string;
  label: string;
  email: string;
  name: string;
  agent_name: string;
  status: keyof typeof states;
  plan?: {
    kind: string;
    name?: string;
    include_descendants?: boolean;
    valid_until?: string;
  };
  outcome?: string;
};

export function OfferRequest({
  uid,
  app,
  agent,
  plan,
}: {
  uid: string;
  app: string;
  agent: string;
  plan?: unknown;
}) {
  const [label, setLabel] = useState("");
  const client = useQueryClient();
  const offer = useMutation({
    mutationFn: () =>
      directoryApi<{ id: string }>("access-requests", "POST", {
        user_id: uid,
        app,
        agent,
        label: label.trim(),
        plan: plan ?? null,
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["request-queue"] }),
  });
  return (
    <div className="space-y-2 border-t pt-3">
      <p>
        向此账号开放单项申请。用户只看到下方名称，审批仅补所选智能体使用权。
      </p>
      <Input
        aria-label="公开申请名称"
        placeholder="可向申请人披露的名称"
        maxLength={80}
        value={label}
        onChange={(e) => setLabel(e.target.value)}
      />
      <Button
        size="sm"
        variant="outline"
        disabled={!label.trim() || offer.isPending || offer.isSuccess}
        onClick={() => offer.mutate()}
      >
        {plan ? "按预检计划开放申请" : "开放智能体使用申请"}
      </Button>
      {offer.data && <p role="status">已开放，申请编号　{offer.data.id}</p>}
      {offer.isError && <p role="alert">{offer.error.message}</p>}
    </div>
  );
}

type GrantOptions = {
  roles: { id: string; app_id: string; name: string; application: string }[];
  departments: { id: string; code: string; name: string; company: string }[];
};

export function GrantOffer({ viewer, uid }: { viewer: string; uid: string }) {
  const [kind, setKind] = useState("role");
  const [target, setTarget] = useState("");
  const [label, setLabel] = useState("");
  const [until, setUntil] = useState("");
  const [descendants, setDescendants] = useState(false);
  const client = useQueryClient();
  const choices = useQuery({
    queryKey: ["grant-options", viewer, uid],
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) =>
      directoryApi<GrantOptions>(
        `access-requests/options?user_id=${encodeURIComponent(uid)}`,
        "GET",
        undefined,
        signal,
      ),
  });
  const role = choices.data?.roles.find((item) => item.id === target);
  const create = useMutation({
    mutationFn: () =>
      directoryApi<{ id: string }>("access-requests", "POST", {
        user_id: uid,
        label: label.trim(),
        kind,
        ...(kind === "role"
          ? { role_id: target, app: role?.app_id }
          : {
              department_id: target,
              include_descendants: descendants,
              valid_until: until || null,
            }),
      }),
    onSuccess: async () => {
      setTarget("");
      setLabel("");
      setUntil("");
      setDescendants(false);
      await client.invalidateQueries({ queryKey: ["request-queue"] });
    },
  });
  if (choices.isError) return <p role="alert">无法读取可申请项。</p>;
  if (!choices.data) return <p>正在核对可申请项…</p>;
  const selectClass = "w-full rounded-md border bg-background p-2";
  return (
    <fieldset
      disabled={create.isPending}
      className="space-y-2 rounded-lg border p-3 text-sm"
    >
      <legend>为此账号开放一项申请</legend>
      <label>
        申请类型
        <select
          className={selectClass}
          value={kind}
          onChange={(e) => {
            setKind(e.target.value);
            setTarget("");
            setLabel("");
            setUntil("");
            setDescendants(false);
            create.reset();
          }}
        >
          <option value="role">应用业务角色</option>
          <option value="department">部门数据范围</option>
        </select>
      </label>
      {kind === "role" ? (
        <>
          <select
            className={selectClass}
            value={target}
            aria-label="申请业务角色"
            onChange={(e) => setTarget(e.target.value)}
          >
            <option value="">选择所属应用中的一个业务角色</option>
            {choices.data.roles.map((item) => (
              <option key={item.id} value={item.id}>
                {item.application} / {item.name}
              </option>
            ))}
          </select>
          <p>仅适用于已有应用使用权的账号，不改变部门范围。</p>
        </>
      ) : (
        <>
          <select
            className={selectClass}
            value={target}
            aria-label="申请部门"
            onChange={(e) => {
              setTarget(e.target.value);
              setDescendants(false);
            }}
          >
            <option value="">选择新增部门</option>
            {choices.data.departments.map((item) => (
              <option key={item.id} value={item.id}>
                {item.company} / {item.name} · {item.code}
              </option>
            ))}
          </select>
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={descendants}
              onChange={(e) => setDescendants(e.target.checked)}
            />
            包含该部门及所有下级部门
          </label>
          <label>
            授权截止日（留空表示不设截止日）
            <Input
              type="date"
              value={until}
              onChange={(e) => setUntil(e.target.value)}
            />
          </label>
          <p>
            部门授权影响各应用的数据范围和按部门继承的使用资格，请单独核对。
          </p>
        </>
      )}
      <Input
        aria-label="单项申请名称"
        placeholder="可向申请人披露的名称"
        value={label}
        maxLength={80}
        onChange={(e) => setLabel(e.target.value)}
      />
      <Button
        size="sm"
        type="button"
        disabled={!target || !label.trim() || (kind === "role" && !role)}
        onClick={() => create.mutate()}
      >
        开放单项申请
      </Button>
      {create.data && <p role="status">已开放，申请编号　{create.data.id}</p>}
      {create.isError && <p role="alert">{create.error.message}</p>}
    </fieldset>
  );
}

function ItemSummary({ row }: { row: Ticket }) {
  const plan = row.plan;
  if (plan?.kind === "department") {
    return (
      <p>
        部门数据范围 · {plan.name} ·{" "}
        {plan.include_descendants ? "含全部下级" : "仅本部门"}
        {" · "}
        {plan.valid_until ? `至 ${plan.valid_until}` : "未设截止日"}
        。跨应用生效，可能继承部门使用资格。
      </p>
    );
  }
  if (plan?.kind === "role")
    return (
      <p>
        业务角色 · {row.name} / {plan.name}，部门范围不变。
      </p>
    );
  return (
    <>
      <p>
        智能体使用权 · {row.name} / {row.agent_name}
      </p>
      {plan && (
        <details>
          <summary>原预检条件</summary>
          <pre className="max-h-48 overflow-auto">
            {JSON.stringify(plan, null, 2)}
          </pre>
        </details>
      )}
    </>
  );
}

export function ReviewQueue({ viewer, uid }: { viewer: string; uid?: string }) {
  const client = useQueryClient();
  const [offset, page] = useState(0);
  const params = new URLSearchParams({ offset: String(offset) });
  if (uid) params.set("user_id", uid);
  const queue = useQuery({
    queryKey: ["request-queue", viewer, uid, offset],
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Ticket[]>(
        `access-requests?${params.toString()}`,
        "GET",
        undefined,
        signal,
      ),
  });
  const decide = useMutation({
    mutationFn: ({
      id,
      action,
    }: {
      id: string;
      action: "approve" | "reject" | "withdraw";
    }) =>
      directoryApi<{ status: string; outcome?: string }>(
        `access-requests/${id}`,
        "POST",
        { action },
      ),
    onSuccess: async () => {
      await Promise.all(
        [
          "request-queue",
          "grant-options",
          "effective",
          "access-timeline",
          "managed-agents",
          "system-applications",
        ].map((key) => client.invalidateQueries({ queryKey: [key] })),
      );
    },
  });
  const outcome = decide.data?.outcome;

  return (
    <section className="space-y-3 text-sm">
      <p>
        每次只审批一项。审批后执行预检，不查询业务数据。超出可转授范围的申请由系统管理员处理。
      </p>
      <Button size="sm" variant="outline" onClick={() => void queue.refetch()}>
        刷新申请
      </Button>
      {decide.isError && <p role="alert">{decide.error.message}</p>}
      {decide.data && (
        <p role="status">
          {outcome
            ? [
                "plan_ready",
                "agent_ready",
                "role_ready",
                "department_ready",
              ].includes(outcome)
              ? "审批完成，预检通过。"
              : "已授权使用智能体，原计划仍受限。请在有效权限中核对。"
            : "处理完成。"}
        </p>
      )}
      {queue.isError ? (
        <p role="alert">无法读取申请。</p>
      ) : queue.isFetching ? (
        <p>读取中…</p>
      ) : !queue.data?.length ? (
        <p>暂无申请</p>
      ) : (
        queue.data.map((row) => (
          <article key={row.id} className="space-y-2 rounded-md border p-3">
            <p>
              <strong>{row.email}</strong> · {states[row.status]}
            </p>
            <p>公开名称　{row.label}</p>
            <ItemSummary row={row} />
            <p className="break-all">申请编号　{row.id}</p>
            {row.status === "pending" && (
              <div className="flex gap-2">
                <Button
                  size="sm"
                  disabled={decide.isPending}
                  onClick={() =>
                    decide.mutate({ id: row.id, action: "approve" })
                  }
                >
                  批准此项
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={decide.isPending}
                  onClick={() =>
                    decide.mutate({ id: row.id, action: "reject" })
                  }
                >
                  拒绝
                </Button>
              </div>
            )}
            {row.status === "offered" && (
              <Button
                size="sm"
                variant="outline"
                disabled={decide.isPending}
                onClick={() =>
                  decide.mutate({ id: row.id, action: "withdraw" })
                }
              >
                撤回目录项
              </Button>
            )}
          </article>
        ))
      )}
      <div className="flex justify-between">
        <Button disabled={!offset} onClick={() => page(offset - 50)}>
          上一页
        </Button>
        <Button
          disabled={queue.data?.length !== 50}
          onClick={() => page(offset + 50)}
        >
          下一页
        </Button>
      </div>
    </section>
  );
}
