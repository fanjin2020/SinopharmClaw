"use client";

import type { Message } from "@langchain/langgraph-sdk";
import { ArrowLeftIcon, CheckCircleIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import {
  PromptInput,
  PromptInputFooter,
  PromptInputSubmit,
  PromptInputTextarea,
} from "@/components/ai-elements/prompt-input";
import { Button } from "@/components/ui/button";
import { AgentAssignmentDialog } from "@/components/workspace/agents/agent-assignment-dialog";
import { AgentDraftReview } from "@/components/workspace/agents/agent-draft-review";
import { ArtifactsProvider } from "@/components/workspace/artifacts";
import { MessageList } from "@/components/workspace/messages";
import { ThreadContext } from "@/components/workspace/messages/context";
import type { Agent } from "@/core/agents";
import { AgentsApiDisabledError, getAgent } from "@/core/agents/api";
import { type AgentDraft, readAgentDraftMessage } from "@/core/agents/draft";
import { useCreateAgent } from "@/core/agents/hooks";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { extractTextFromMessage } from "@/core/messages/utils";
import { useThreadStream } from "@/core/threads/hooks";
import { uuid } from "@/core/utils/uuid";

export default function NewAgentPage() {
  const { user } = useAuth();
  return <AgentDraftPage key={user?.id} />;
}

function AgentDraftPage() {
  const { t } = useI18n();
  const router = useRouter();
  const [threadId] = useState(() => uuid());
  const [agentName] = useState(() => `agent-${uuid()}`);
  const [agent, setAgent] = useState<Agent | null>(null);
  const [assignmentOpen, setAssignmentOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const [saving, setSaving] = useState(false);
  const saveInProgress = useRef(false);
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    // 切换账号或离开页面后，旧请求不应继续读取草稿或向新页面推送提示。
    return () => {
      active.current = false;
    };
  }, []);
  const createAgent = useCreateAgent();
  const { thread, sendMessage } = useThreadStream({
    threadId: undefined,
    displayThreadId: threadId,
    context: { mode: "flash", is_bootstrap: true, bootstrap_draft: true },
  });

  const busy = sending || thread.isLoading;
  const { messages, latestReply } = useMemo(() => {
    let latestReply: ReturnType<typeof readAgentDraftMessage> | null = null;
    const messages: Message[] = [
      { id: "agent-draft-welcome", type: "ai", content: t.agents.draftOpening },
    ];
    for (const message of thread.messages) {
      if (message.type === "human") latestReply = null;
      if (message.type === "ai") {
        latestReply = readAgentDraftMessage(extractTextFromMessage(message));
        if (latestReply.hasDraftBlock) {
          messages.push({
            ...message,
            content:
              latestReply.text ||
              (latestReply.draft ? t.agents.draftReady : ""),
          });
          continue;
        }
      }
      messages.push(message);
    }
    return { messages, latestReply };
  }, [thread.messages, t.agents.draftOpening, t.agents.draftReady]);

  const draft = !busy && !thread.error ? (latestReply?.draft ?? null) : null;
  const draftIncomplete = !busy && latestReply?.hasDraftBlock && !draft;

  async function handleChatSubmit(text: string) {
    if (!text.trim() || busy || saving || agent) return;
    setSending(true);
    try {
      await sendMessage(threadId, { text: text.trim(), files: [] });
    } catch {
      if (active.current) toast.error(t.agents.draftReplyFailed);
    } finally {
      if (active.current) setSending(false);
    }
  }

  async function handleCreate(draft: AgentDraft) {
    if (busy || agent || saveInProgress.current) return;
    saveInProgress.current = true;
    setSaving(true);
    try {
      const saved = await createAgent.mutateAsync({
        name: agentName,
        ...draft,
      });
      if (active.current) setAgent(saved);
    } catch (error) {
      if (!active.current) return;
      // 写入可能成功但响应丢失。按本次标识和配置重新查询，避免重复创建。
      const stored = await getAgent(agentName).catch(() => null);
      if (!active.current) return;
      if (
        stored?.display_name === draft.display_name &&
        stored.description === draft.description &&
        stored.soul?.trim() === draft.soul
      ) {
        setAgent(stored);
      } else {
        toast.error(
          error instanceof AgentsApiDisabledError
            ? t.agents.createDisabled
            : t.agents.agentSaveFailed,
        );
      }
    } finally {
      saveInProgress.current = false;
      if (active.current) setSaving(false);
    }
  }

  return (
    <ThreadContext.Provider value={{ thread }}>
      <ArtifactsProvider>
        <div className="flex size-full flex-col">
          <header className="flex shrink-0 items-center gap-3 border-b px-4 py-3">
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={t.agents.backToGallery}
              disabled={saving}
              onClick={() => router.push("/workspace/agents")}
            >
              <ArrowLeftIcon className="size-4" />
            </Button>
            <h1 className="text-sm font-semibold">
              {t.agents.createPageTitle}
            </h1>
          </header>

          <main className="flex min-h-0 flex-1 flex-col">
            <div className="flex min-h-0 flex-1 justify-center">
              <MessageList
                className="size-full pt-8"
                threadId={threadId}
                thread={thread}
                messages={messages}
                enableSidecarActions={false}
              />
            </div>

            <div className="bg-background shrink-0 border-t px-4 py-4">
              <div className="mx-auto w-full max-w-(--container-width-md)">
                {agent ? (
                  <div className="flex flex-col items-center gap-4 rounded-2xl border px-4 py-6 text-center">
                    <CheckCircleIcon className="text-primary size-8" />
                    <p className="font-semibold" role="status">
                      {t.agents.agentCreatedForName.replace(
                        "{name}",
                        agent.display_name ?? agent.name,
                      )}
                    </p>
                    <div className="flex flex-wrap justify-center gap-2">
                      <Button
                        onClick={() =>
                          router.push(
                            `/workspace/agents/${agent.name}/chats/new`,
                          )
                        }
                      >
                        {t.agents.startChatting}
                      </Button>
                      {agent.can_assign ? (
                        <Button
                          variant="outline"
                          onClick={() => setAssignmentOpen(true)}
                        >
                          {t.agents.assignment.action}
                        </Button>
                      ) : null}
                      <Button
                        variant="outline"
                        onClick={() => router.push("/workspace/agents")}
                      >
                        {t.agents.backToGallery}
                      </Button>
                    </div>
                  </div>
                ) : (
                  <div className="space-y-3">
                    <div className="flex flex-wrap gap-2">
                      <AgentDraftReview
                        draft={draft}
                        saving={saving}
                        onConfirm={(value) => void handleCreate(value)}
                      />
                      {latestReply && !draft ? (
                        <Button
                          variant="outline"
                          disabled={busy || saving}
                          onClick={() =>
                            void handleChatSubmit(t.agents.draftGenerateMessage)
                          }
                        >
                          {t.agents.draftGenerate}
                        </Button>
                      ) : null}
                    </div>
                    {draftIncomplete ? (
                      <p
                        className="text-muted-foreground text-sm"
                        role="status"
                      >
                        {t.agents.draftIncomplete}
                      </p>
                    ) : null}
                    <PromptInput
                      disabled={busy || saving}
                      onSubmit={({ text }) => handleChatSubmit(text)}
                    >
                      <PromptInputTextarea
                        autoFocus
                        aria-label={t.agents.createPageSubtitle}
                        placeholder={
                          draft
                            ? t.agents.draftRevise
                            : t.agents.createPageSubtitle
                        }
                        disabled={busy || saving}
                      />
                      <PromptInputFooter className="justify-end">
                        <PromptInputSubmit
                          disabled={busy || saving}
                          status={busy ? "submitted" : undefined}
                        />
                      </PromptInputFooter>
                    </PromptInput>
                  </div>
                )}
              </div>
            </div>
          </main>
          {agent?.can_assign && assignmentOpen ? (
            <AgentAssignmentDialog
              agent={agent}
              onClose={() => setAssignmentOpen(false)}
            />
          ) : null}
        </div>
      </ArtifactsProvider>
    </ThreadContext.Provider>
  );
}
