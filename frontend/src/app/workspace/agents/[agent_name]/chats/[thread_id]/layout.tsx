"use client";

import { useParams } from "next/navigation";

import { ChatProviders } from "@/components/workspace/chats/chat-providers";
import { useAuth } from "@/core/auth/AuthProvider";

export default function AgentChatLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { agent_name } = useParams<{ agent_name: string }>();
  const { user } = useAuth();
  // 按账号和助手重建输入控制器，避免复用上一助手的正文、临时附件与侧栏内容。
  return (
    <ChatProviders key={JSON.stringify([user?.id, agent_name])}>
      {children}
    </ChatProviders>
  );
}
