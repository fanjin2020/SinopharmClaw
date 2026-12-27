import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

import { api } from "./api";

type Candidate = {
  token: string;
  agent: string;
  skill: string;
  title: string;
  app?: string;
  actions?: string;
  period?: string;
};
type Scope = { token: string; app: string; name: string };
type Card = {
  expires_in: number;
  items: Candidate[];
  scopes?: Scope[];
  stage?: "catalog" | "confirm";
  can_continue?: boolean;
};
type Selection = string | undefined | null;
const PAGE_SIZE = 5;

// 未出现卡片时沿用正常调度。取消或切换会话时保留草稿，绝不替用户选择第一项。
export function useRouteSelection(thread: string, reference: string) {
  const [card, show] = useState<Card | null>(null);
  const [search, filter] = useState("");
  const [page, move] = useState(0);
  const [expired, expire] = useState(false);
  const [rejected, reject] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const question = useRef("");
  const refining = useRef<AbortController | null>(null);
  const pending = useRef<((value: Selection) => void) | null>(null);
  const generation = useRef<AbortController | null>(null);
  const checking = useRef(false);
  useEffect(() => {
    const active = new AbortController();
    generation.current = active;
    return () => {
      active.abort();
      refining.current?.abort();
      show(null);
      pending.current?.(null);
      pending.current = null;
    };
  }, [thread, reference]);
  useEffect(() => {
    if (!card) return;
    const timer = setTimeout(() => {
      refining.current?.abort();
      expire(true);
    }, card.expires_in * 1000);
    return () => clearTimeout(timer);
  }, [card]);
  const finish = (token: Selection) => {
    refining.current?.abort();
    pending.current?.(token);
    pending.current = null;
    show(null);
  };
  const choose = useCallback(
    async (text: string): Promise<Selection> => {
      if (
        !text.trim() ||
        text.trimStart().startsWith("/") ||
        text.length > 3000
      )
        return;
      if (pending.current || checking.current) return null;
      const id = generation.current;
      if (!id || id.signal.aborted) return null;
      checking.current = true;
      const controller = new AbortController();
      const abort = () => controller.abort();
      const timer = setTimeout(abort, 4500);
      id.signal.addEventListener("abort", abort, { once: true });
      try {
        const result = await api<Card | null>(
          "/route-options",
          {
            thread,
            reference,
            text,
          },
          controller.signal,
        );
        if (id.signal.aborted) return null;
        if (!result?.items.length && !result?.scopes?.length) return;
        question.current = text;
        setBusy(false);
        setFailed(false);
        reject(false);
        expire(false);
        filter("");
        move(0);
        show(result);
        return new Promise<Selection>((resolve) => {
          pending.current = resolve;
        });
      } catch {
        // 预览故障不阻塞普通消息，正式请求仍由后端校验权限与歧义。
        return id.signal.aborted ? null : undefined;
      } finally {
        clearTimeout(timer);
        id.signal.removeEventListener("abort", abort);
        checking.current = false;
      }
    },
    [thread, reference],
  );

  // 搜索及选择均由服务端复核并换号。失败、取消或切换会话时不能转回自动执行。
  async function refine(token: string) {
    if (!card || !pending.current || busy || expired) return;
    const controller = new AbortController();
    refining.current?.abort();
    refining.current = controller;
    setBusy(true);
    try {
      const result = await api<Card | null>(
        "/route-options",
        { thread, reference, text: question.current, refine: token },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      const expected = card.stage === "catalog" ? "confirm" : "catalog";
      if (!result?.items.length || result.stage !== expected) {
        setFailed(true);
        return;
      }
      filter("");
      move(0);
      reject(false);
      show({ ...result, scopes: card.scopes });
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const items =
    card?.items.filter((c) =>
      [c.agent, c.skill, c.title, c.actions, c.period]
        .join(" ")
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
    ) ?? [];
  const count = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const showScopes = !card?.stage && (rejected || !card?.items.length);
  const dialog = card && (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) finish(null);
      }}
    >
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>
            {card.stage === "confirm"
              ? "确认本次使用的技能"
              : "选择本次使用的技能"}
          </DialogTitle>
          <DialogDescription>
            请核对业务方向。只对当前问题生效，执行时会再次检查授权。
          </DialogDescription>
        </DialogHeader>
        {expired ? (
          <p role="status">候选已过期，请返回重新发送问题。</p>
        ) : failed ? (
          <p role="alert">无法核验候选或权限已变化，请返回重新发送问题。</p>
        ) : busy ? (
          <p role="status">正在核验可用技能…</p>
        ) : showScopes ? (
          <>
            <p className="text-sm">
              {rejected
                ? "请选择要搜索的应用。"
                : "没有匹配的候选，可在指定应用中补选。"}
            </p>
            {card.scopes?.map((scope) => (
              <Button
                key={scope.token}
                variant="outline"
                className="h-auto whitespace-normal"
                onClick={() => void refine(scope.token)}
              >
                搜索我能使用的技能 · {scope.name}
              </Button>
            ))}
            {card.can_continue && !rejected && (
              <Button variant="ghost" onClick={() => finish(undefined)}>
                不指定技能，继续发送
              </Button>
            )}
          </>
        ) : (
          <>
            {(card.stage === "catalog" || card.items.length > PAGE_SIZE) && (
              <Input
                aria-label="搜索候选"
                placeholder="搜索智能体或技能"
                value={search}
                onChange={(e) => {
                  filter(e.target.value);
                  move(0);
                }}
              />
            )}
            <div className="max-h-[45vh] space-y-2 overflow-y-auto">
              {!items.length && (
                <p role="status">没有匹配的技能，请调整搜索词。</p>
              )}
              {items
                .slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)
                .map((option) => (
                  <Button
                    variant="outline"
                    className="h-auto w-full flex-col items-start gap-1 py-2 text-left break-all whitespace-normal"
                    key={option.token}
                    onClick={() => {
                      if (card.stage === "catalog") void refine(option.token);
                      else finish(option.token);
                    }}
                  >
                    <strong>
                      {option.app && (
                        <>
                          {card.scopes?.find((s) => s.app === option.app)
                            ?.name ?? option.app}{" "}
                          /{" "}
                        </>
                      )}
                      {option.agent} · {option.skill}
                    </strong>
                    <span className="text-muted-foreground text-sm">
                      {option.title}
                    </span>
                    {option.actions && (
                      <span className="text-muted-foreground text-xs">
                        {option.period} · {option.actions}
                      </span>
                    )}
                    {card.stage === "confirm" && (
                      <span className="text-primary">确认使用此技能</span>
                    )}
                  </Button>
                ))}
            </div>
            {count > 1 && (
              <div className="flex items-center justify-between">
                <Button
                  variant="ghost"
                  disabled={!page}
                  onClick={() => move(page - 1)}
                >
                  上一页
                </Button>
                <span>
                  {page + 1} / {count}
                </span>
                <Button
                  variant="ghost"
                  disabled={page + 1 >= count}
                  onClick={() => move(page + 1)}
                >
                  下一页
                </Button>
              </div>
            )}
            {!card.stage && !!card.scopes?.length && (
              <Button variant="secondary" onClick={() => reject(true)}>
                以上都不合适
              </Button>
            )}
          </>
        )}
        <Button variant="outline" onClick={() => finish(null)}>
          返回修改
        </Button>
      </DialogContent>
    </Dialog>
  );
  return { choose, dialog };
}
