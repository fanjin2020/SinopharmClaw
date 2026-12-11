import { getMessageRunId } from "./run-duration";
import type { MessageGroup } from "./utils";

/**
 * 定位拥有每个运行的工作空间变化摘要的单 UI 位置。
 * 单从 `(threadId, runId)` 解决卡，所
 * 以每 AI 个跑步的电文都会使一个相同的副本——当模型
 * 发出一个以上的终端助理泡来时，跑步会以一个以上的终端助理
 * 泡来结束，而中间答字永远不会得到一个工具调用。 将卡放
 * 在跑步的最后一个助理泡上，而不是在每个#4555下重复。
 *
 * 返回组索引而不是消息ID,因为终端助理组持有的
 * 是一个完全一个消息，并且该消息的ID可能缺失。
 *
 * 候选人被限制在 `assistant` 组，与
 * `getRunDurationDisplaysByGroupIndex` 接受跑跑最后一组任何类型的比
 * 赛不同。 不对称是负载而不是监督:跑跑的时间由 `MessageList`
 * 围绕每组，而此卡则由 `MessageListItem` 提供，
 * `MessageList` 只为 `human` / `assistant` 引用。
 * 组合。如果运行以 `assistant:processing`
 * 组合结束，则选择一个从未使牌产生和默不
 * 作声地丢出牌的位置，那么就不要将两个帮助者统一起来。
 */
export function getWorkspaceChangeAnchorGroupIndices(
  groups: MessageGroup[],
): Set<number> {
  const anchorByRunId = new Map<string, number>();

  groups.forEach((group, groupIndex) => {
    if (group.type !== "assistant") {
      return;
    }
    for (const message of group.messages) {
      if (message.type !== "ai") {
        continue;
      }
      const runId = getMessageRunId(message);
      if (runId) {
        anchorByRunId.set(runId, groupIndex);
      }
    }
  });

  return new Set(anchorByRunId.values());
}
