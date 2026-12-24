"use client";

import {
  BotIcon,
  DownloadIcon,
  MessageSquareIcon,
  Settings2Icon,
  Trash2Icon,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { type ComponentProps, type ReactElement, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { skillTitle } from "@/components/workspace/capabilities/skill-presentation";
import { exportAgentPackage, useDeleteAgent } from "@/core/agents";
import type { Agent } from "@/core/agents";
import { agentSkillScope } from "@/core/agents/skill-scope";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { AgentAssignmentDialog } from "./agent-assignment-dialog";
import { AgentSettingsDialog } from "./agent-settings-dialog";

interface AgentCardProps {
  agent: Agent;
}

/**
 * 在实际剪接时，以工具提示 ONLY 揭示全文。
 * 克扣被用指针在扳机自取的相框上输入来测量，既覆盖单行
 * `truncate` (宽)又覆盖多行 `line-clamp`
 * (高),因此未被压缩的内容从不出出出多余的工具提示。
 */
function TruncatedTooltip({
  text,
  children,
}: {
  text: string;
  children: ReactElement;
}) {
  const [truncated, setTruncated] = useState(false);
  return (
    <Tooltip>
      <TooltipTrigger
        asChild
        onPointerEnter={(e) => {
          const el = e.currentTarget;
          setTruncated(
            el.scrollWidth > el.clientWidth ||
              el.scrollHeight > el.clientHeight,
          );
        }}
      >
        {children}
      </TooltipTrigger>
      {truncated && (
        <TooltipContent className="max-w-xs text-wrap break-words">
          {text}
        </TooltipContent>
      )}
    </Tooltip>
  );
}

/**
 * 长，由用户控制的标签智能体模型，技能，工具
 * 组，绝不能打碎卡片布局:宽度被封入到父版上
 * 并用椭圆来截取文本，在悬浮上显示出全部值。
 */
function TruncatedBadge({
  label,
  variant,
  className,
}: {
  label: string;
  variant: ComponentProps<typeof Badge>["variant"];
  className?: string;
}) {
  return (
    <TruncatedTooltip text={label}>
      <Badge
        variant={variant}
        className={cn("block max-w-full truncate", className)}
      >
        {label}
      </Badge>
    </TruncatedTooltip>
  );
}

export function AgentCard({ agent }: AgentCardProps) {
  const displayName = agent.display_name?.length
    ? agent.display_name
    : agent.name;
  const { t, locale } = useI18n();
  const { names, assigned } = agentSkillScope(agent);
  const skillNames = agent.is_assigned ? names : agent.skills;
  const hasSkills = (skillNames?.length ?? 0) > 0;
  const skillLabel = agent.is_assigned
    ? locale === "en-US"
      ? "Shared skills"
      : "共享技能"
    : locale === "en-US"
      ? "Bound skills"
      : "已绑定技能";
  const router = useRouter();
  const deleteAgent = useDeleteAgent();
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [assignmentOpen, setAssignmentOpen] = useState(false);
  const [exporting, setExporting] = useState(false);

  function handleChat() {
    router.push(`/workspace/agents/${agent.name}/chats/new`);
  }

  async function handleDelete() {
    try {
      await deleteAgent.mutateAsync(agent.name);
      toast.success(t.agents.deleteSuccess);
      setDeleteOpen(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleExport() {
    setExporting(true);
    try {
      const agentPackage = await exportAgentPackage(agent.name);
      const blob = new Blob([JSON.stringify(agentPackage, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${agent.name}.sinopharm-agent.json`;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
      toast.success(t.agents.exportSuccess);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    } finally {
      setExporting(false);
    }
  }

  return (
    <>
      <Card className="group flex flex-col transition-shadow hover:shadow-md">
        <CardHeader className="pb-3">
          <div className="flex min-w-0 items-start justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <div className="bg-primary/10 text-primary flex h-9 w-9 shrink-0 items-center justify-center rounded-lg">
                <BotIcon className="h-5 w-5" />
              </div>
              <div className="min-w-0">
                <TruncatedTooltip text={displayName}>
                  <CardTitle className="truncate text-base">
                    {displayName}
                  </CardTitle>
                </TruncatedTooltip>
                {agent.model && (
                  <TruncatedBadge
                    label={agent.model}
                    variant="secondary"
                    className="mt-0.5 text-xs"
                  />
                )}
              </div>
            </div>
            {agent.is_assigned && (
              <Badge variant="secondary">{t.agents.assignment.assigned}</Badge>
            )}
            {agent.can_assign && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => setAssignmentOpen(true)}
              >
                {t.agents.assignment.action}
              </Button>
            )}
          </div>
          {agent.description && (
            <TruncatedTooltip text={agent.description}>
              <CardDescription className="mt-2 line-clamp-2 text-sm">
                {agent.description}
              </CardDescription>
            </TruncatedTooltip>
          )}
        </CardHeader>

        {((agent.tool_groups?.length ?? 0) > 0 || hasSkills) && (
          <CardContent className="pt-0 pb-3">
            <div className="flex flex-wrap gap-1">
              {agent.tool_groups?.map((group) => (
                <TruncatedBadge
                  key={`tg:${group}`}
                  label={group}
                  variant="outline"
                  className="text-xs"
                />
              ))}
              {hasSkills && skillNames && (
                <p className="text-muted-foreground w-full pt-1 text-xs">
                  {skillLabel} · {skillNames.length}
                </p>
              )}
              {skillNames?.map((skill) => (
                <TruncatedBadge
                  key={`sk:${skill}`}
                  label={skillTitle(
                    skill,
                    locale,
                    assigned?.find((item) => item.name === skill)?.category,
                  )}
                  variant="secondary"
                  className="text-xs"
                />
              ))}
            </div>
          </CardContent>
        )}

        <CardFooter className="mt-auto flex items-center justify-between gap-2 pt-3">
          <Button size="sm" className="flex-1" onClick={handleChat}>
            <MessageSquareIcon className="mr-1.5 h-3.5 w-3.5" />
            {t.agents.chat}
          </Button>
          {!agent.is_assigned && (
            <div className="flex gap-1">
              <Button
                size="icon"
                variant="ghost"
                className="h-8 w-8 shrink-0"
                onClick={handleExport}
                disabled={exporting}
                title={t.agents.exportAgent}
              >
                <DownloadIcon className="h-3.5 w-3.5" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                className="h-8 w-8 shrink-0"
                onClick={() => setSettingsOpen(true)}
                title={t.agents.settings}
              >
                <Settings2Icon className="h-3.5 w-3.5" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                className="text-destructive hover:text-destructive h-8 w-8 shrink-0"
                onClick={() => setDeleteOpen(true)}
                title={t.agents.delete}
              >
                <Trash2Icon className="h-3.5 w-3.5" />
              </Button>
            </div>
          )}
        </CardFooter>
      </Card>

      {assignmentOpen && agent.can_assign && (
        <AgentAssignmentDialog
          agent={agent}
          onClose={() => setAssignmentOpen(false)}
        />
      )}

      {/* 智能体设置——只在打开时挂载，所以其形态状态总是从最
          新的智能体道具(避免重开时的 stale 值)再播。 */}
      {settingsOpen && (
        <AgentSettingsDialog
          agent={agent}
          open={settingsOpen}
          onOpenChange={setSettingsOpen}
        />
      )}

      {/* 删除确认 */}
      <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t.agents.delete}</DialogTitle>
            <DialogDescription>{t.agents.deleteConfirm}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setDeleteOpen(false)}
              disabled={deleteAgent.isPending}
            >
              {t.common.cancel}
            </Button>
            <Button
              variant="destructive"
              onClick={handleDelete}
              disabled={deleteAgent.isPending}
            >
              {deleteAgent.isPending ? t.common.loading : t.common.delete}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
