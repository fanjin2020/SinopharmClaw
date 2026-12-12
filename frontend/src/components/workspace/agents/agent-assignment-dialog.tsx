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
import { Input } from "@/components/ui/input";
import {
  loadAgentAssignments,
  saveAgentAssignments,
  type Agent,
} from "@/core/agents";
import { GatewayApiError } from "@/core/api/errors";
import { loadAdminUsers } from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

export function AgentAssignmentDialog({
  agent,
  onClose,
}: {
  agent: Agent;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const text = t.agents.assignment;
  const client = useQueryClient();
  const queryKey = ["agent-assignments", user?.id, agent.name];
  const accounts = useQuery({
    queryKey: ["admin-users", user?.id],
    queryFn: ({ signal }) => loadAdminUsers(signal),
  });
  const assignment = useQuery({
    queryKey,
    queryFn: ({ signal }) => loadAgentAssignments(agent.name, signal),
    refetchOnMount: "always",
  });
  const [filter, setFilter] = useState("");
  const [draft, setDraft] = useState<string[] | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const selected = new Set(draft ?? assignment.data ?? []);
  const visible = accounts.data?.filter(
    (account) =>
      account.id !== user?.id &&
      account.email.toLowerCase().includes(filter.trim().toLowerCase()),
  );
  const ready =
    Boolean(accounts.data && assignment.data) &&
    !accounts.error &&
    !assignment.error &&
    !assignment.isFetching;

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready || !draft || pending) return;
    setPending(true);
    setError("");
    try {
      const saved = await saveAgentAssignments(agent.name, draft);
      client.setQueryData(queryKey, saved);
      void client.invalidateQueries({ queryKey: ["agents"] });
      toast.success(text.saved);
      onClose();
    } catch (failure) {
      setError(
        failure instanceof GatewayApiError ? failure.message : text.saveFailed,
      );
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
        className="flex max-h-[calc(100dvh-2rem)] flex-col overflow-hidden"
        showCloseButton={!pending}
      >
        <DialogHeader className="shrink-0">
          <DialogTitle>{text.action}</DialogTitle>
          <DialogDescription>
            {text.description.replace(
              "{name}",
              agent.display_name ?? agent.name,
            )}
          </DialogDescription>
        </DialogHeader>
        <form className="flex min-h-0 flex-col gap-3" onSubmit={save}>
          {accounts.error || assignment.error ? (
            <div className="space-y-2">
              <p role="alert" className="text-destructive text-sm">
                {text.loadFailed}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  void accounts.refetch();
                  void assignment.refetch();
                }}
              >
                {t.administration.reload}
              </Button>
            </div>
          ) : ready ? (
            <>
              <Input
                className="shrink-0"
                type="search"
                placeholder={text.search}
                aria-label={text.search}
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
              />
              <div className="min-h-0 overflow-y-auto overscroll-contain rounded-md border">
                {visible?.length ? (
                  visible.map((account) => (
                    <label
                      key={account.id}
                      className="flex min-w-0 cursor-pointer items-center gap-3 border-b px-3 py-2.5 last:border-b-0"
                    >
                      <input
                        type="checkbox"
                        className="size-4 shrink-0"
                        checked={selected.has(account.id)}
                        disabled={pending}
                        onChange={(event) => {
                          if (event.target.checked) selected.add(account.id);
                          else selected.delete(account.id);
                          setDraft([...selected]);
                        }}
                      />
                      <span className="min-w-0 text-sm wrap-anywhere">
                        {account.email}
                      </span>
                      {account.disabled && (
                        <span className="text-muted-foreground ml-auto shrink-0 text-xs">
                          {t.administration.users.disabled}
                        </span>
                      )}
                    </label>
                  ))
                ) : (
                  <p className="text-muted-foreground p-3 text-sm">
                    {text.empty}
                  </p>
                )}
              </div>
            </>
          ) : (
            <p role="status" className="text-muted-foreground text-sm">
              {t.common.loading}
            </p>
          )}
          {error && (
            <p role="alert" className="text-destructive shrink-0 text-sm">
              {error}
            </p>
          )}
          <DialogFooter className="shrink-0">
            <Button
              type="button"
              variant="outline"
              disabled={pending}
              onClick={onClose}
            >
              {t.common.cancel}
            </Button>
            <Button type="submit" disabled={!ready || !draft || pending}>
              {pending ? t.common.loading : t.common.save}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
