import type { Message } from "@langchain/langgraph-sdk";

import type { Translations } from "@/core/i18n";
import type { AgentThread } from "@/core/threads/types";

export type ExtensionSettings = Readonly<
  Record<string, boolean | number | string>
>;
export type SurfaceSlot = "page";
export type SurfaceContext = {
  namespace: string;
  locale: string;
  settings: ExtensionSettings;
  threadId?: string;
  signal: AbortSignal;
  callBackend: FrontendServices["callBackend"];
  /** 主机在导航前解决了当前会话的所有权。在旧主机上无法使用。 */
  openConversation?: (threadId: string) => Promise<void>;
};
export type PluginSurface = {
  id: string;
  slot: SurfaceSlot;
  title: string;
  /** 页面表面的可选侧边栏条目。主机拥有其 URL. */
  navigation?: { label: string; labelZh?: string; icon?: string };
  /** 同步上山。同步工作必须观察 context.signal. */
  mount: (
    root: HTMLElement,
    context: SurfaceContext,
  ) => { dispose: () => void };
};
export type FrontendContribution = {
  viewer_id?: string | null;
  namespace: string;
  module: string | null;
  entry: string | null;
  /** 已知的传输:内置-v1和资产-v1;每个插件未知值失败。 */
  transport?: string | null;
  title: string;
  description: string;
  settings: ExtensionSettings;
  backend_actions?: string[];
};
export type ConversationActionContext = {
  thread: AgentThread;
  messages?: Message[];
};
export type FrontendServices = {
  callBackend: (
    action: string,
    payload: Record<string, unknown>,
  ) => Promise<unknown>;
  conversationText: (context: ConversationActionContext) => Promise<string>;
  latestVisibleAnswer?: (
    context: ConversationActionContext,
  ) => Promise<{ id: string; text: string } | null>;
  showMessage: (message: string) => void;
};
export type ConversationAction = {
  id: string;
  label: string;
  icon: string;
  available: (settings: ExtensionSettings) => boolean;
  execute: (
    context: ConversationActionContext,
    services: FrontendServices,
  ) => Promise<void>;
};
export type ConversationActionGroup = {
  label: string;
  icon: string;
  actions: ConversationAction[];
};

export type ExtensionMention = {
  namespace: string;
  provider: string;
  id: string;
  label: string;
};
export type MentionContext = Pick<
  SurfaceContext,
  "namespace" | "locale" | "settings" | "threadId" | "signal" | "callBackend"
>;
export type MentionProvider = {
  id: string;
  label: string;
  search: (
    query: string,
    context: MentionContext,
  ) => Promise<readonly { id: string; label: string; description?: string }[]>;
};

/** 浏览器包 API v1. 模块由可信任的部署操作员安装。 */
export interface FrontendExtension {
  apiVersion: 1;
  module: string;
  icon?: string;
  surfaces?: PluginSurface[];
  mentionProviders?: MentionProvider[];
  conversationActions?: (
    t: Translations,
    locale?: string,
  ) => ConversationActionGroup;
}
