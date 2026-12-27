"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import type { AccountOptions } from "@/core/organization/audience";
import { directoryApi, refreshDirectory } from "@/core/organization/directory";

type Preview = {
  batch_id: string;
  counts: {
    ready: number;
    already: number;
    outside: number;
    missing: number;
    conflict: number;
  };
  details: { user_id: string; status: string }[];
};

type Result = {
  batch_id: string;
  changed: number;
  skipped: number;
  replayed: boolean;
};

const statusNames: Record<string, string> = {
  ready: "可处理",
  already: "无需变更",
  missing: "缺少应用成员资格",
  conflict: "账号或版本冲突",
};

export function BatchRoles({
  ids,
  options,
}: {
  ids: string[];
  options?: AccountOptions;
}) {
  const { user } = useAuth();
  const client = useQueryClient();
  const [app, setApp] = useState("");
  const [role, setRole] = useState("");
  const [operation, setOperation] = useState("add");
  const [preview, setPreview] = useState<Preview>();
  const [snapshot, setSnapshot] = useState("");
  const [undo, setUndo] = useState("");
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const payload = {
    app_id: app,
    role_id: role,
    operation,
    user_ids: ids,
  };
  const current = JSON.stringify(payload);
  const plan = current === snapshot ? preview : undefined;
  const add = operation === "add";
  const roles = options?.roles.filter((item) => item.app_id === app) ?? [];

  async function submit(action: "preview" | "apply" | "undo") {
    if (pending || !user) return;
    setPending(true);
    setError("");
    setMessage("");
    try {
      if (action === "preview") {
        setPreview(undefined);
        const next = await directoryApi<Preview>(
          "directory/role-batches/preview",
          "POST",
          payload,
        );
        setPreview(next);
        setSnapshot(current);
        return;
      }
      if (action === "apply" && !plan) return;
      const result = await directoryApi<Result>(
        action === "apply"
          ? "directory/role-batches/apply"
          : "directory/role-batches/undo",
        "POST",
        { batch_id: action === "apply" ? plan?.batch_id : undo.trim() },
      );
      setPreview(undefined);
      const verb = action === "undo" ? "撤回" : add ? "新增" : "移除";
      setMessage(
        `批次 ${result.batch_id}，${verb} ${result.changed} 项，跳过 ${result.skipped} 项${result.replayed ? "（已处理）" : ""}`,
      );
      if (action === "apply" && add) setUndo(result.batch_id);
      if (action === "undo") setUndo("");
      void refreshDirectory(client, user.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "批次操作失败，请重试");
    } finally {
      setPending(false);
    }
  }

  return (
    <fieldset
      disabled={pending}
      className="space-y-3 rounded-lg border p-3 text-sm"
    >
      <legend className="px-1 font-medium">批量增减业务角色</legend>
      <p>
        已选 {ids.length} 个账号，每批最多 500 个。只调整已加入应用的普通用户。
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <select
          className="bg-background rounded-md border p-2"
          aria-label="目标应用"
          value={app}
          onChange={(e) => {
            setApp(e.target.value);
            setRole("");
          }}
        >
          <option value="">选择应用</option>
          {options?.applications
            .filter((a) => a.enabled)
            .map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
        </select>
        <select
          aria-label="目标业务角色"
          className="bg-background rounded-md border p-2"
          value={role}
          onChange={(e) => setRole(e.target.value)}
        >
          <option value="">选择业务角色</option>
          {roles.map((r) => (
            <option key={r.id} value={r.id}>
              {r.name}
            </option>
          ))}
        </select>
        <select
          aria-label="业务角色操作"
          className="bg-background rounded-md border p-2"
          value={operation}
          onChange={(e) => setOperation(e.target.value)}
        >
          <option value="add">新增</option>
          <option value="remove">移除</option>
        </select>
        <Button
          type="button"
          variant="outline"
          disabled={
            !ids.length || ids.length > 500 || !roles.some((r) => r.id === role)
          }
          onClick={() => void submit("preview")}
        >
          预览变更
        </Button>
      </div>
      {plan && (
        <div className="space-y-2">
          <p role="status">
            可{add ? "新增" : "移除"} {plan.counts.ready} 项，
            {add ? "已有" : "未分配"} {plan.counts.already} 项，
            缺少应用成员资格 {plan.counts.missing} 项， 超出管辖或不可见{" "}
            {plan.counts.outside} 项， 冲突 {plan.counts.conflict} 项
          </p>
          <details>
            <summary>查看本级账号明细</summary>
            <ul className="max-h-40 overflow-auto">
              {plan.details.map((row) => (
                <li key={row.user_id}>
                  {row.user_id} · {statusNames[row.status]}
                </li>
              ))}
            </ul>
          </details>
          <Button
            type="button"
            disabled={!plan.counts.ready}
            onClick={() => void submit("apply")}
          >
            确认{add ? "新增" : "移除"} {plan.counts.ready} 项
          </Button>
        </div>
      )}
      {message && (
        <p className="break-all" role="status">
          {message}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      <div className="flex items-center gap-2">
        <Input
          aria-label="待撤回批次号"
          placeholder="输入本人提交的新增批次号"
          value={undo}
          onChange={(event) => setUndo(event.target.value)}
        />
        <Button
          type="button"
          variant="outline"
          disabled={!undo.trim()}
          onClick={() => {
            if (
              window.confirm(
                "只撤回本批新增且之后未被单独调整的角色，确认撤回？",
              )
            )
              void submit("undo");
          }}
        >
          撤回批次
        </Button>
      </div>
    </fieldset>
  );
}
