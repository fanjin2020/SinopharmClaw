"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { Application } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { AudienceEditor, type Audience } from "./audience-editor";
import type { AgentEntry } from "./managed-agent-tree";

export type AgentAction =
  | { mode: "create"; app?: string }
  | { mode: "edit" | "grant" | "remove"; entry: AgentEntry };
const labels = {
  create: "新增智能体",
  edit: "修改智能体",
  grant: "授权智能体",
  remove: "删除智能体",
};

export function ManagedAgentDialog({
  action,
  apps,
  onClose,
  refresh,
}: {
  action: AgentAction;
  apps: Application[];
  onClose: () => void;
  refresh: () => Promise<void>;
}) {
  const { mode } = action;
  const row = "entry" in action ? action.entry : undefined;
  // 打开时固定应用版本，不用后台刷新后的版本号覆盖别人的修改。
  const [snapshot] = useState(apps);
  const [appId, setId] = useState(
    (action.mode === "create"
      ? action.app === ""
        ? undefined
        : action.app
      : row?.app_id) ??
      snapshot[0]?.id ??
      "",
  );
  const app = snapshot.find((a) => a.id === appId);
  const [audience, setAudience] = useState<Audience>(() => ({
    user_ids: [],
    company_ids: [],
    ...(row && app?.selections?.[row.id]),
    all_members: row ? (app?.agents[row.id] ?? false) : false,
  }));
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{
    id: string;
    audience?: {
      app?: string;
      all_members: boolean;
      users: string[];
      companies: string[];
    };
    skills?: string[] | null;
    tools?: string[] | null;
    soul: string;
    settings: {
      display_name?: string;
      description?: string;
      database_follow_up_context?: boolean;
    };
  }>();
  const [draft, setDraft] = useState(false);
  async function version(id: string, publish = false) {
    if (!row) return;
    setBusy(true);
    setError("");
    const path = "agents/" + row.id + "/versions/" + id;
    try {
      if (!publish) {
        const data = await directoryApi<{
          soul: string;
          settings: {
            display_name?: string;
            description?: string;
            database_follow_up_context?: boolean;
          };
        }>(path);
        setPreview({ ...data, id });
        return;
      }
      if (
        !window.confirm(
          "将此版本的工作指令、名称和对话设置发布到当前受众，保留现有权限。确认继续？",
        )
      )
        return;
      await directoryApi(
        path + "?updated_at=" + encodeURIComponent(row.updated_at),
        "POST",
      );
      await refresh();
      toast.success("已发布");
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }
  const [error, setError] = useState("");
  const input = mode === "create" || mode === "edit";
  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const data = new FormData(e.currentTarget);
    const path = row ? "agents/" + row.id : "agents";
    setBusy(true);
    setError("");
    try {
      let pending = false;
      if (input) {
        const title = data.get("display_name");
        if (typeof title !== "string" || !title.trim())
          throw new Error("请填写智能体名称");
        const saved = await directoryApi<{ pending?: boolean }>(
          path,
          row ? "PUT" : "POST",
          {
            display_name: title.trim(),
            description: data.get("description"),
            soul: data.get("soul"),
            follow_up: data.has("follow_up"),
            ...(row
              ? { updated_at: row.updated_at, draft }
              : { app_id: appId }),
          },
        );
        pending = !!saved.pending;
      } else if (mode === "grant" && app) {
        await directoryApi(path + "/grants", "PUT", {
          app_id: app.id,
          revision: app.revision,
          user_ids: audience.user_ids,
          company_ids: audience.company_ids ?? [],
          all_members: !!audience.all_members,
        });
      } else if (mode === "remove" && row) {
        await directoryApi(
          path +
            "?" +
            new URLSearchParams({ updated_at: row.updated_at }).toString(),
          "DELETE",
        );
      } else {
        throw new Error("请先选择应用");
      }
      await refresh();
      toast.success(
        pending ? "草稿已提交，待系统管理员审核发布" : labels[mode] + "成功",
      );
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败，请刷新后重试");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent
        showCloseButton={!busy}
        className={
          mode === "grant"
            ? "max-h-[92dvh] overflow-y-auto sm:max-w-5xl"
            : "max-h-[90dvh] overflow-y-auto sm:max-w-xl"
        }
      >
        <DialogHeader>
          <DialogTitle>
            {labels[mode]}
            {!input && " · " + row?.display_name}
          </DialogTitle>
          <DialogDescription>
            {mode === "grant"
              ? "仅应用成员可使用。部门授权控制使用资格，数据范围沿用账号权限。"
              : mode === "create"
                ? "默认指定账号或部门，创建后请单独授权。"
                : mode === "edit"
                  ? "修改对所有使用此智能体的账号生效。"
                  : "将删除智能体、授权及其专属记忆，无法撤销。业务库和员工记录不会被删除。"}
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-4 text-sm" onSubmit={(e) => void submit(e)}>
          <fieldset disabled={busy} className="min-w-0 space-y-4">
            {(mode === "create" || mode === "grant") && (
              <label className="block font-medium">
                所属应用
                <select
                  required
                  disabled={!!row?.app_id}
                  className="bg-background mt-1 w-full rounded-lg border p-2"
                  value={appId}
                  onChange={(e) => {
                    setId(e.target.value);
                    setAudience({ user_ids: [], company_ids: [] });
                  }}
                >
                  <option value="">请选择应用</option>
                  {snapshot.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                      {!x.enabled && "（已停用）"}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {input && (
              <>
                <label className="block space-y-1">
                  智能体名称
                  <Input
                    name="display_name"
                    defaultValue={row?.display_name}
                    required
                    maxLength={100}
                    placeholder="例如 组织人员分析"
                  />
                </label>
                <label className="block space-y-1">
                  简介
                  <Textarea
                    name="description"
                    defaultValue={row?.description}
                    maxLength={4000}
                    placeholder="说明适合回答哪些问题"
                  />
                </label>
                <label className="block space-y-1">
                  工作指令
                  <Textarea
                    className="max-h-72 min-h-36"
                    name="soul"
                    defaultValue={row?.soul}
                    maxLength={100000}
                    placeholder="说明回答口径、输出格式和工作要求"
                  />
                </label>
                <label className="bg-muted/50 flex items-start gap-2 rounded-lg p-3">
                  <input
                    type="checkbox"
                    name="follow_up"
                    className="mt-1"
                    defaultChecked={row?.follow_up ?? true}
                  />
                  <span>
                    连续追问
                    <small className="text-muted-foreground mt-1 block">
                      数据查询可引用当前会话的历史条件，轮数在聊天上下文中配置。
                    </small>
                  </span>
                </label>
              </>
            )}
            {mode === "edit" && row && (
              <div className="grid gap-3 rounded-lg border p-3 text-sm">
                <label>
                  <input
                    type="checkbox"
                    checked={draft}
                    onChange={(e) => setDraft(e.target.checked)}
                  />{" "}
                  保存为待审核草稿
                </label>
                <small className="text-muted-foreground">
                  分级管理员修改已共享的智能体时自动提交审核。恢复历史版本不会恢复旧名单、工具或技能权限。
                </small>
                {!!row.versions?.length && (
                  <details>
                    <summary className="cursor-pointer">
                      审核与版本记录（最近 {row.versions.length} 条）
                    </summary>
                    <div className="max-h-72 overflow-auto">
                      {row.versions.map((v) => (
                        <div key={v.id} className="border-b py-2">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span>
                              {v.status} · {v.title} ·{" "}
                              {new Date(v.created_at).toLocaleString("zh-CN")}
                            </span>
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={busy}
                              onClick={() => void version(v.id)}
                            >
                              查看版本
                            </Button>
                          </div>
                          {preview?.id === v.id && (
                            <div className="bg-muted my-2 space-y-2 rounded p-3">
                              <p>
                                {preview.settings.display_name} ·{" "}
                                {preview.settings.description}
                              </p>
                              <p>
                                连续追问{" "}
                                {preview.settings.database_follow_up_context ===
                                false
                                  ? "关"
                                  : "开"}
                              </p>
                              {preview.audience && (
                                <p>
                                  版本受众　
                                  {preview.audience.all_members
                                    ? "应用全员"
                                    : `指定 ${preview.audience.users.length} 个账号、${preview.audience.companies.length} 个部门`}
                                </p>
                              )}
                              <p>
                                技能　
                                {preview.skills?.length
                                  ? preview.skills.join("、")
                                  : "未单独指定"}
                              </p>
                              <p>
                                工具组　
                                {preview.tools?.length
                                  ? preview.tools.join("、")
                                  : "未单独指定"}
                              </p>
                              <pre className="whitespace-pre-wrap">
                                {preview.soul}
                              </pre>
                              {v.status !== "已批准" && (
                                <Button
                                  type="button"
                                  disabled={busy}
                                  onClick={() => void version(v.id, true)}
                                >
                                  {v.status === "待审核"
                                    ? "批准发布"
                                    : "恢复此版本"}
                                </Button>
                              )}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            )}
            {mode === "grant" && app && (
              <>
                <div className="flex flex-wrap gap-4">
                  {[false, true].map((all) => (
                    <label
                      key={String(all)}
                      className="flex items-center gap-2"
                    >
                      <input
                        type="radio"
                        name="mode"
                        checked={!!audience.all_members === all}
                        onChange={() =>
                          setAudience({ ...audience, all_members: all })
                        }
                      />
                      {all ? "应用全员" : "指定账号／部门"}
                    </label>
                  ))}
                </div>
                {!audience.all_members && (
                  <AudienceEditor
                    exclude={row?.owner}
                    value={audience}
                    onChange={setAudience}
                  />
                )}
              </>
            )}
          </fieldset>
          {error && (
            <p role="alert" className="text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={onClose}
            >
              取消
            </Button>
            <Button
              type="submit"
              variant={mode === "remove" ? "destructive" : "default"}
              disabled={
                busy || ((mode === "grant" || mode === "create") && !app)
              }
            >
              {busy
                ? "正在处理…"
                : mode === "remove"
                  ? "确认删除"
                  : mode === "grant"
                    ? "保存授权"
                    : "保存"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
