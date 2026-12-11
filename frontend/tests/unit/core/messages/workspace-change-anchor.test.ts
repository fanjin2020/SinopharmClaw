import type { Message } from "@langchain/langgraph-sdk";
import { describe, expect, test } from "@rstest/core";

import { getMessageGroups } from "@/core/messages/utils";
import { getWorkspaceChangeAnchorGroupIndices } from "@/core/messages/workspace-change-anchor";

function message(
  id: string,
  type: Message["type"],
  content: string,
  runId?: string,
): Message {
  return {
    id,
    type,
    content,
    ...(runId ? { run_id: runId } : {}),
  } as Message;
}

function toolCall(id: string, runId: string, callId: string): Message {
  return {
    ...message(id, "ai", "", runId),
    tool_calls: [{ id: callId, name: "write_file", args: {} }],
  } as Message;
}

function toolResult(id: string, runId: string, callId: string): Message {
  return {
    ...message(id, "tool", "ok", runId),
    tool_call_id: callId,
  } as Message;
}

describe("workspace change card placement", () => {
  test("anchors one card on the run's last assistant bubble", () => {
    // 固定运行，其模式发布答题文字，从未获得工具调用:两
    // 个终端助理泡沫共用一个 run_id #4555)。
    const groups = getMessageGroups([
      message("human-1", "human", "Update the config"),
      message("ai-middle", "ai", "Let me check the repo first.", "run-1"),
      toolCall("ai-tool-1", "run-1", "call-1"),
      toolResult("tool-1", "run-1", "call-1"),
      message("ai-final", "ai", "Done. I updated two files.", "run-1"),
    ]);

    expect(groups.map((group) => group.type)).toEqual([
      "human",
      "assistant",
      "assistant:processing",
      "assistant",
    ]);
    expect([...getWorkspaceChangeAnchorGroupIndices(groups)]).toEqual([3]);
  });

  test("anchors one card per run across consecutive turns", () => {
    const groups = getMessageGroups([
      message("human-1", "human", "First task"),
      message("ai-1-middle", "ai", "Working on it.", "run-1"),
      message("ai-1-final", "ai", "First answer", "run-1"),
      message("human-2", "human", "Second task"),
      message("ai-2-final", "ai", "Second answer", "run-2"),
    ]);

    expect([...getWorkspaceChangeAnchorGroupIndices(groups)]).toEqual([2, 4]);
  });

  test("ignores groups that never render the card", () => {
    // 处理组持有工具步骤并携带相同的 run_id,
    // 但卡片只能由终端助理出泡来提供。
    const groups = getMessageGroups([
      message("human-1", "human", "Just run a tool"),
      toolCall("ai-tool-1", "run-1", "call-1"),
      toolResult("tool-1", "run-1", "call-1"),
    ]);

    expect(getWorkspaceChangeAnchorGroupIndices(groups).size).toBe(0);
  });

  test("skips assistant bubbles without a run id", () => {
    // 牌从 threadId, runId 解出。 有没
    // 有 run_id 的泡泡不能取出一个而不能要求锚。
    const groups = getMessageGroups([
      message("human-1", "human", "Hello"),
      message("ai-final", "ai", "Hi there"),
    ]);

    expect(getWorkspaceChangeAnchorGroupIndices(groups).size).toBe(0);
  });

  test("keeps the streaming bubble anchored while the turn is still loading", () => {
    // 中流只包含内容的信息留在处理组，因
    // 此运行还没有终端泡，也没有卡片位置。
    const messages = [
      message("human-1", "human", "Update the config"),
      message("ai-middle", "ai", "Let me check the repo first.", "run-1"),
    ];

    const streaming = getMessageGroups(messages, {
      isCurrentTurnLoading: true,
    });
    expect(getWorkspaceChangeAnchorGroupIndices(streaming).size).toBe(0);

    const settled = getMessageGroups([
      ...messages,
      message("ai-final", "ai", "Done.", "run-1"),
    ]);
    expect([...getWorkspaceChangeAnchorGroupIndices(settled)]).toEqual([2]);
  });
});
