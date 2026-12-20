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

type Candidate = { token: string; agent: string; skill: string; title: string };
type Card = { expires_in: number; items: Candidate[] };
type Selection = string | undefined | null;
const PAGE_SIZE = 5;

// 未出现卡片时沿用正常调度。取消或切换会话时保留草稿，绝不替用户选择第一项。
export function useRouteSelection(thread: string, reference: string) {
  const [card, show] = useState<Card | null>(null);
  const [search, filter] = useState("");
  const [page, move] = useState(0);
  const [expired, expire] = useState(false);
  const pending = useRef<((value: Selection) => void) | null>(null);
  const generation = useRef<AbortController | null>(null);
  const checking = useRef(false);
  useEffect(() => {
    const active = new AbortController();
    generation.current = active;
    return () => {
      active.abort();
      show(null);
      pending.current?.(null);
      pending.current = null;
    };
  }, [thread, reference]);
  useEffect(() => {
    if (!card) return;
    const timer = setTimeout(() => expire(true), card.expires_in * 1000);
    return () => clearTimeout(timer);
  }, [card]);
  const finish = (token: string | null) => {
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
        if (!result?.items.length) return;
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

  const items =
    card?.items.filter((c) =>
      [c.agent, c.skill, c.title]
        .join(" ")
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
    ) ?? [];
  const count = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const dialog = card && (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) finish(null);
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>选择本次使用的技能</DialogTitle>
          <DialogDescription>
            请核对业务方向。只对当前问题生效，执行时会再次检查授权。
          </DialogDescription>
        </DialogHeader>
        {expired ? (
          <p role="status">候选已过期，请返回重新发送问题。</p>
        ) : (
          <>
            {card.items.length > PAGE_SIZE && (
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
                    onClick={() => finish(option.token)}
                  >
                    <strong>
                      {option.agent} · {option.skill}
                    </strong>
                    <span className="text-muted-foreground text-sm">
                      {option.title}
                    </span>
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
