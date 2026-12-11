import type { Translations } from "@/core/i18n";

import type {
  ConversationAction,
  ConversationActionGroup,
  FrontendContribution,
  FrontendExtension,
} from "./contracts";

/** 评价每个贡献边界内依赖本地端的插件调用。 */
export function resolveConversationActions(
  extension: FrontendExtension,
  contribution: FrontendContribution,
  t: Translations,
  locale: string,
): ConversationActionGroup | undefined {
  try {
    const group = extension.conversationActions?.(t, locale);
    if (group == null) return;
    const { label, icon, actions } = group;
    if (
      typeof label !== "string" ||
      !label.trim() ||
      typeof icon !== "string" ||
      !Array.isArray(actions)
    ) {
      // 被误报的同业工厂不得泄露一个被拒绝的许诺
      void Promise.resolve(group).catch(() => undefined);
      throw new Error("Invalid conversation action group");
    }
    const ids = new Set<string>();
    const visible: ConversationAction[] = [];
    for (const action of actions) {
      const { id, label, icon, available, execute } = action;
      if (
        typeof id !== "string" ||
        !id.trim() ||
        ids.has(id) ||
        typeof label !== "string" ||
        !label.trim() ||
        typeof icon !== "string" ||
        typeof available !== "function" ||
        typeof execute !== "function"
      )
        throw new Error("Invalid conversation action");
      ids.add(id);
      const enabled = available.call(action, contribution.settings);
      if (typeof enabled !== "boolean") {
        // 拒绝同步可用， 同时观察任何最终拒绝。
        void Promise.resolve(enabled).catch(() => undefined);
        throw new Error("Invalid action availability");
      }
      if (enabled)
        visible.push({
          id,
          label,
          icon,
          available: (settings) => available.call(action, settings),
          execute: (context, services) =>
            execute.call(action, context, services),
        });
    }
    // 复制验证的值， 所以插件获取器不会再次被 React 评估。
    return visible.length ? { label, icon, actions: visible } : undefined;
  } catch (error) {
    console.warn(
      `Plugin conversation actions unavailable: ${contribution.namespace}`,
      error,
    );
    return undefined;
  }
}
