"use client";

import { ChevronDown } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { getAgent, listAgents } from "@/core/agents/api";
import type { Agent } from "@/core/agents/types";

type Assistant = Pick<Agent, "name" | "display_name" | "application_name">;

function label(agent: Assistant) {
  const name = agent.display_name ?? agent.name;
  return agent.application_name ? `${agent.application_name} / ${name}` : name;
}

export function AssistantSwitcher({
  current,
  disabled,
  navigate,
  english = false,
}: {
  current?: Assistant;
  disabled?: boolean;
  navigate: (path: string) => void;
  english?: boolean;
}) {
  const automatic = english ? "Auto routing" : "自动调度";
  const title = current ? label(current) : automatic;
  // 小屏分别保留应用和助手的简称，避免长应用名挤掉助手名。
  const compact =
    current?.application_name && title.length > 7
      ? Array.from(current.application_name).slice(0, 2).join("") +
        "/" +
        Array.from(current.display_name ?? current.name)
          .slice(0, 3)
          .join("")
      : null;
  const [open, setOpen] = useState(false);
  const [agents, setAgents] = useState<Assistant[]>([]);
  const [search, filter] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const requests = useRef({ revision: 0 });
  useEffect(() => {
    const active = requests.current;
    return () => {
      active.revision++;
    };
  }, []);

  function close() {
    requests.current.revision++;
    setOpen(false);
    setAgents([]);
  }

  async function refresh() {
    const attempt = ++requests.current.revision;
    setOpen(true);
    setFailed(false);
    setBusy(true);
    filter("");
    try {
      const live = await listAgents();
      if (attempt === requests.current.revision) {
        setAgents(
          live
            .filter((item) => item.name !== current?.name)
            .map(({ name, display_name, application_name }) => ({
              name,
              display_name,
              application_name,
            })),
        );
      }
    } catch {
      if (attempt === requests.current.revision) setFailed(true);
    } finally {
      if (attempt === requests.current.revision) setBusy(false);
    }
  }

  async function choose(target: Assistant) {
    const attempt = ++requests.current.revision;
    setBusy(true);
    try {
      // 再取详情防止打开列表后被撤权或改绑。新地址只含助手标识，不复制原会话数据。
      const live = await getAgent(target.name);
      if (attempt !== requests.current.revision) return;
      if (live.name !== target.name || label(live) !== label(target)) {
        throw new Error();
      }
      close();
      navigate(`/workspace/agents/${encodeURIComponent(live.name)}/chats/new`);
    } catch {
      if (attempt === requests.current.revision) {
        setAgents([]);
        setFailed(true);
        setBusy(false);
      }
    }
  }

  const matches = agents.filter((item) =>
    `${label(item)} ${item.name}`
      .toLowerCase()
      .includes(search.trim().toLowerCase()),
  );
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="max-w-[33vw] shrink-0 gap-1 px-2 text-xs sm:max-w-[30vw]"
        title={title}
        aria-label={`${english ? "Switch assistant" : "切换助手"} · ${title}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => void refresh()}
      >
        {compact && <span className="truncate sm:hidden">{compact}</span>}
        <span className={compact ? "hidden truncate sm:inline" : "truncate"}>
          {title}
        </span>
        <ChevronDown className="size-3" />
      </Button>
      <Dialog open={open} onOpenChange={(value) => !value && close()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {english ? "Switch assistant" : "切换助手"}
            </DialogTitle>
            <DialogDescription>
              {english
                ? "Switching opens a separate chat. Drafts stay in their original chat. Attachments and references are not copied."
                : "切换后打开独立会话。草稿留在原会话，附件和引用不会转给其他助手。"}
            </DialogDescription>
          </DialogHeader>
          {current && (
            <Button
              variant="outline"
              disabled={disabled}
              onClick={() => {
                close();
                navigate("/workspace/chats/new");
              }}
            >
              {automatic}
            </Button>
          )}
          {failed ? (
            <p role="alert">
              {english
                ? "Access could not be verified. Reopen the list to try again."
                : "无法核验当前授权，请重新打开列表。"}
            </p>
          ) : busy ? (
            <p role="status">
              {english ? "Checking access…" : "正在核验授权…"}
            </p>
          ) : (
            <>
              {agents.length > 5 && (
                <Input
                  aria-label={english ? "Search assistants" : "搜索助手"}
                  placeholder={
                    english ? "Application or assistant" : "应用或智能体"
                  }
                  value={search}
                  onChange={(event) => filter(event.target.value)}
                />
              )}
              <div className="max-h-[45dvh] space-y-1 overflow-y-auto">
                {!matches.length && (
                  <p role="status" className="text-muted-foreground text-sm">
                    {english
                      ? "No other assistants found."
                      : "暂无其他匹配的助手。"}
                  </p>
                )}
                {matches.map((item) => (
                  <Button
                    key={item.name}
                    variant="ghost"
                    disabled={disabled}
                    className="h-auto w-full flex-col items-start text-left break-all whitespace-normal"
                    onClick={() => void choose(item)}
                  >
                    <span>{label(item)}</span>
                    {item.display_name && item.display_name !== item.name && (
                      <span className="text-muted-foreground text-xs">
                        {item.name}
                      </span>
                    )}
                  </Button>
                ))}
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
