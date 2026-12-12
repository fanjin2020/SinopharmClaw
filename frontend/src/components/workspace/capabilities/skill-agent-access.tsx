"use client";

import { useQueryClient } from "@tanstack/react-query";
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
import { AgentAssignmentDialog } from "@/components/workspace/agents/agent-assignment-dialog";
import { getAgent } from "@/core/agents/api";
import { useUpdateAgent } from "@/core/agents/hooks";
import type { Agent } from "@/core/agents/types";
import { useI18n } from "@/core/i18n/hooks";
import type { Skill } from "@/core/skills/type";

import { skillTitle } from "./skill-presentation";

function implicitSkills(agent: Agent) {
  return agent.skills == null && !agent.database_source_ids?.length;
}

export function SkillAgentAccess({
  skill,
  agents,
  onClose,
}: {
  skill: Skill;
  agents: Agent[];
  onClose: () => void;
}) {
  const { locale } = useI18n();
  const en = locale === "en-US";
  const owned = agents.filter((item) => !item.is_assigned);
  const [name, setName] = useState(owned[0]?.name);
  const agent = owned.find((item) => item.name === name);
  const bound = agent?.skills?.includes(skill.name) ?? false;
  const [assign, setAssign] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const client = useQueryClient();
  const update = useUpdateAgent();
  const changed = en
    ? "The agent changed. Check the latest bindings and try again."
    : "智能体配置已变化，请核对最新绑定后重试。";

  async function save() {
    if (!agent || busy) return;
    setBusy(true);
    setError("");
    try {
      // 另一个窗口可能刚刚保存过绑定。重新读取后只变更本项，保留其他技能及排列顺序。
      const fresh = await getAgent(agent.name);
      if (
        fresh.is_assigned ||
        fresh.name !== agent.name ||
        implicitSkills(fresh)
      ) {
        await client.invalidateQueries({ queryKey: ["agents"] });
        setError(changed);
        return;
      }
      const current = fresh.skills ?? [];
      if (current.includes(skill.name) === bound) {
        const skills = bound
          ? current.filter((id) => id !== skill.name)
          : [...current, skill.name];
        const result = await update.mutateAsync({
          name: fresh.name,
          request: { skills },
        });
        if (!result.skills || result.skills.includes(skill.name) === bound) {
          setError(changed);
          return;
        }
      } else {
        await client.invalidateQueries({ queryKey: ["agents"] });
      }
      toast.success(en ? "Agent skills updated" : "智能体技能已更新");
      onClose();
    } catch {
      setError(
        en
          ? "Unable to update this agent. Check permissions and retry."
          : "更新失败，请检查智能体权限后重试。",
      );
    } finally {
      setBusy(false);
    }
  }
  if (assign && agent?.can_assign)
    return <AgentAssignmentDialog agent={agent} onClose={onClose} />;
  const paused =
    agent?.database_source_ids?.length &&
    (agent.database_capabilities?.skill_guidance === false ||
      agent.database_capabilities?.data_query === false);
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent data-testid="skill-agent-access" className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="break-all">
            {en ? "Configure access" : "配置权限"} ·{" "}
            {skillTitle(skill.name, locale, skill.category)}
          </DialogTitle>
          <DialogDescription>
            {en
              ? "Binding affects everyone assigned to the agent. Assigning an account shares the whole agent. Data access still follows each account's roles and organization."
              : "绑定或解除会影响已获分配的所有账号。分配账号会共享整个智能体，查询数据仍受各账号的角色和组织范围限制。"}
          </DialogDescription>
        </DialogHeader>
        {owned.length ? (
          <label className="grid gap-2 text-sm">
            {en ? "My agents" : "我的智能体"}
            <select
              className="bg-background h-9 w-full min-w-0 rounded-md border px-2"
              disabled={busy}
              value={name ?? ""}
              onChange={(e) => {
                setName(e.target.value);
                setError("");
              }}
            >
              {!agent && (
                <option value="" disabled>
                  {en ? "Select an agent" : "请选择智能体"}
                </option>
              )}
              {owned.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.display_name ?? item.name} ·{" "}
                  {item.skills?.includes(skill.name)
                    ? en
                      ? "Bound"
                      : "已绑定"
                    : en
                      ? "Unbound"
                      : "未绑定"}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <p className="text-sm">
            {en ? "Create an agent first." : "请先创建自己的智能体。"}
          </p>
        )}
        {agent && implicitSkills(agent) && (
          <p className="text-muted-foreground text-sm">
            {en
              ? "This agent uses each user's enabled skills. Choose a fixed list in agent settings before sharing."
              : "此智能体默认使用各账号自己的启用项。请先在智能体设置中取消全选模式并保存要共享的技能。"}
          </p>
        )}
        {Boolean(paused) && (
          <p className="text-sm">
            {en
              ? "Enable data queries and skill guidance in agent settings to use this skill."
              : "请在智能体设置中同时启用数据查询和技能指引，绑定后才能使用。"}
          </p>
        )}
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        <DialogFooter>
          {agent?.can_assign && bound && (
            <Button
              disabled={busy}
              variant="outline"
              onClick={() => setAssign(true)}
            >
              {en ? "Assign agent to accounts" : "分配智能体给账号"}
            </Button>
          )}
          {agent && !implicitSkills(agent) && (
            <Button
              disabled={busy || (!bound && !skill.enabled)}
              variant={bound ? "destructive" : "default"}
              onClick={() => void save()}
            >
              {bound
                ? en
                  ? "Unbind skill"
                  : "解除绑定"
                : en
                  ? "Bind skill"
                  : "绑定技能"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
