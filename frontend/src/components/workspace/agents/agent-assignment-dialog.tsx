"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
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
import {
  AudienceEditor,
  type Audience,
} from "@/components/workspace/administration/audience-editor";
import {
  loadAgentAssignments,
  saveAgentAssignments,
  type Agent,
} from "@/core/agents";
import { GatewayApiError } from "@/core/api/errors";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { audienceDelta } from "@/core/organization/audience";

export function AgentAssignmentDialog({
  agent,
  onClose,
}: {
  agent: Agent;
  onClose: () => void;
}) {
  const { user } = useAuth();
  const { t } = useI18n();
  const text = t.agents.assignment;
  const client = useQueryClient();
  const queryKey = ["agent-assignments", user?.id, agent.name];
  const assignment = useQuery({
    queryKey,
    queryFn: ({ signal }) => loadAgentAssignments(agent.name, signal),
    refetchOnMount: "always",
  });
  const [draft, setDraft] = useState<Audience | null>(null);
  const [original, setOriginal] = useState<Audience>();
  function edit(next: Audience) {
    if (!draft) setOriginal(assignment.data);
    setDraft(next);
  }
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const current = draft ?? assignment.data;
  async function save() {
    if (!draft || pending) return;
    setPending(true);
    setError("");
    try {
      const saved = await saveAgentAssignments(agent.name, {
        delta: audienceDelta(original, draft),
        ...(draft.all_members !== original?.all_members
          ? { all_members: draft.all_members }
          : {}),
      });
      client.setQueryData(queryKey, saved);
      for (const key of ["agents", "system-applications"])
        void client.invalidateQueries({ queryKey: [key] });
      toast.success(text.saved);
      onClose();
    } catch (e) {
      setError(e instanceof GatewayApiError ? e.message : text.saveFailed);
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent
        className="max-h-[92dvh] overflow-y-auto sm:max-w-4xl"
        showCloseButton={!pending}
      >
        <DialogHeader>
          <DialogTitle>
            {text.action} · {agent.display_name ?? agent.name}
          </DialogTitle>
          <DialogDescription>
            左侧选择部门，右侧勾选账号或启用部门动态授权。批量选择管理员只授予使用权，不会修改账号角色。
          </DialogDescription>
        </DialogHeader>
        {assignment.error ? (
          <p role="alert">
            {text.loadFailed}
            <Button variant="ghost" onClick={() => void assignment.refetch()}>
              重试
            </Button>
          </p>
        ) : !current ? (
          <p>{t.common.loading}</p>
        ) : (
          <fieldset disabled={pending} className="min-w-0 space-y-4">
            {current.all_members !== undefined && (
              <div className="space-y-2">
                <div className="flex gap-4">
                  {[false, true].map((all) => (
                    <label
                      className="flex items-center gap-2 text-sm"
                      key={String(all)}
                    >
                      <input
                        type="radio"
                        name="mode"
                        checked={current.all_members === all}
                        onChange={() => edit({ ...current, all_members: all })}
                      />
                      {all ? "应用全员" : "指定账号／部门"}
                    </label>
                  ))}
                </div>
                <p className="text-muted-foreground text-xs">
                  只有所属应用的成员可以使用。切换到应用全员时保留原指定名单。
                </p>
              </div>
            )}
            {!current.all_members && (
              <AudienceEditor
                value={current}
                onChange={edit}
                exclude={user?.id}
                searchLabel={text.search}
              />
            )}
          </fieldset>
        )}
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={pending}
            onClick={onClose}
          >
            {t.common.cancel}
          </Button>
          <Button
            disabled={
              pending || !draft || assignment.isFetching || !!assignment.error
            }
            onClick={() => void save()}
          >
            {pending ? t.common.loading : t.common.save}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
