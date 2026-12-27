"use client";

import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";
import { refreshSkillViews } from "@/core/skills/refresh";
import type { Skill } from "@/core/skills/type";

import { builtinSkillPresentation } from "./skill-presentation";

type Library = {
  builtins: Array<
    Pick<Skill, "name" | "description" | "enabled"> & { removed: boolean }
  >;
  locked: string[];
};
type Action = "lock" | "restore" | "view";

async function request<T>(
  path: string,
  method = "GET",
  password?: string,
): Promise<T> {
  const res = await gatewayFetchRelative("/api/skills/" + path, {
    method,
    cache: "no-store",
    ...(password !== undefined
      ? {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ password }),
        }
      : {}),
  });
  if (!res.ok)
    await throwGatewayApiError(res, "技能操作失败，请检查权限与输入");
  return (await res.json()) as T;
}

function showError(err: unknown) {
  toast.error(err instanceof Error ? err.message : "技能操作失败");
}

function useRefreshSkills() {
  const client = useQueryClient();
  return () => refreshSkillViews(client);
}

export function BuiltinAction({
  name,
  removed = false,
  onChanged,
}: {
  name: string;
  removed?: boolean;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const refresh = useRefreshSkills();
  async function change() {
    if (
      !window.confirm(
        removed
          ? "恢复后，此技能将在工作区重新启用。继续吗？"
          : "将对所有用户移除该内置技能，已选用它的智能体将无法调用。可从内置技能库恢复。继续吗？",
      )
    )
      return;
    setBusy(true);
    try {
      await request(
        "library/" + encodeURIComponent(name),
        removed ? "POST" : "DELETE",
      );
      await refresh();
      onChanged();
      toast.success(removed ? "已恢复并启用" : "已移除，可在内置技能库恢复");
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Button
      variant="ghost"
      size="sm"
      className={removed ? "" : "text-destructive"}
      disabled={busy}
      aria-label={(removed ? "恢复内置技能 " : "删除内置技能 ") + name}
      onClick={() => void change()}
    >
      {removed ? "恢复" : "删除"}
    </Button>
  );
}

// 口令和解密正文只保存在弹窗内。关闭时销毁组件，不写入查询缓存或浏览器存储。
export function SkillContent({
  name,
  category,
  onChanged,
  historyButton,
}: {
  name: string;
  category: "public" | "custom" | "locked";
  historyButton?: ReactNode;
  onChanged: () => void;
}) {
  const [content, setContent] = useState<string | null>(null);
  const [action, setAction] = useState<Action | null>(null);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const refresh = useRefreshSkills();
  function reset() {
    setContent(null);
    setAction(null);
    setPassword("");
    setConfirm("");
  }
  async function load() {
    setBusy(true);
    try {
      const res = await request<{ content: string }>(
        "document/" + encodeURIComponent(name) + "?category=" + category,
      );
      setContent(res.content);
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }
  async function submit() {
    if (!action) return;
    if (action === "lock" && password !== confirm) {
      toast.error("两次口令不一致");
      return;
    }
    setBusy(true);
    try {
      const res = await request<{ content: string }>(
        "vault/" + encodeURIComponent(name) + "/" + action,
        "POST",
        password,
      );
      reset();
      if (action === "view") {
        setContent(res.content);
        return;
      }
      await refresh();
      onChanged();
      toast.success(
        action === "lock"
          ? "已加密，智能体暂停调用"
          : "已恢复技能，请核对启用状态",
      );
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
      setPassword("");
      setConfirm("");
    }
  }
  return (
    <section className="min-w-0 space-y-3">
      <div className="flex flex-wrap gap-2">
        {content !== null ? (
          <Button size="sm" variant="outline" onClick={reset}>
            关闭正文
          </Button>
        ) : (
          category !== "locked" && (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void load()}
            >
              查看 SKILL.md
            </Button>
          )
        )}
        {category === "custom" && content !== null && !busy && historyButton}
        {category === "custom" && (
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => {
              reset();
              setAction("lock");
            }}
          >
            加密
          </Button>
        )}
        {category === "locked" &&
          (["view", "restore"] as const).map((op) => (
            <Button
              key={op}
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => {
                reset();
                setAction(op);
              }}
            >
              {op === "view" ? "解密查看" : "解密恢复"}
            </Button>
          ))}
      </div>
      {action && (
        <div className="bg-muted space-y-2 rounded-lg p-3 text-sm">
          <p>
            {action === "lock"
              ? "加密后暂停调用，附件及历史一起封存。请保管好独立口令，遗失无法找回。旧会话及已有备份不会被清除。"
              : action === "view"
                ? "仅显示本次正文，技能仍保持加密。"
                : "解密后将恢复文件、附件及历史，已启用的技能可能被已授权智能体调用。"}
          </p>
          <Input
            autoComplete="new-password"
            aria-label="技能口令"
            type="password"
            placeholder="独立口令，10 至 256 个字符"
            maxLength={256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {action === "lock" && (
            <Input
              autoComplete="new-password"
              aria-label="再次输入技能口令"
              type="password"
              placeholder="再次输入口令"
              maxLength={256}
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
            />
          )}
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={busy || password.trim().length < 10}
              onClick={() => void submit()}
            >
              {action === "lock"
                ? "确认加密"
                : action === "view"
                  ? "确认查看"
                  : "确认恢复"}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={reset}>
              取消
            </Button>
          </div>
        </div>
      )}
      {content !== null && (
        <pre
          className="bg-muted max-h-[48vh] overflow-auto rounded-lg p-4 text-sm break-words whitespace-pre-wrap"
          tabIndex={0}
        >
          {content}
        </pre>
      )}
    </section>
  );
}

export function SkillLibrary({ admin }: { admin: boolean }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Library | null>(null);
  async function load() {
    try {
      setItems(await request<Library>("library"));
    } catch (error) {
      showError(error);
      setOpen(false);
    }
  }
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        onClick={() => {
          setItems(null);
          setOpen(true);
          void load();
        }}
      >
        内置技能库
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle>内置技能库</DialogTitle>
            <DialogDescription>
              内置技能默认可用。管理员可统一移除或恢复。个人技能在详情中加密后可在此解密。
            </DialogDescription>
          </DialogHeader>
          {!items ? (
            "正在加载…"
          ) : (
            <>
              {items.locked.length > 0 && (
                <>
                  <h3 className="font-semibold">我的加密技能</h3>
                  {items.locked.map((name) => (
                    <div key={name} className="space-y-2 rounded-lg border p-3">
                      <strong>{name}</strong>
                      <SkillContent
                        name={name}
                        category="locked"
                        onChanged={() => void load()}
                      />
                    </div>
                  ))}
                </>
              )}
              {items.builtins.map((item) => (
                <div key={item.name} className="space-y-2 border-t pt-3">
                  <div className="flex items-center justify-between gap-2">
                    <strong>
                      {builtinSkillPresentation[item.name]?.title ?? item.name}
                    </strong>
                    <span className="text-muted-foreground ml-auto text-xs">
                      {item.removed
                        ? "已移除"
                        : item.enabled
                          ? "已启用"
                          : "已停用"}
                    </span>
                    {admin && (
                      <BuiltinAction
                        name={item.name}
                        removed={item.removed}
                        onChanged={() => void load()}
                      />
                    )}
                  </div>
                  <p className="text-muted-foreground text-sm">
                    {item.description}
                  </p>
                  {!item.removed && (
                    <SkillContent
                      name={item.name}
                      category="public"
                      onChanged={() => void load()}
                    />
                  )}
                </div>
              ))}
            </>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
