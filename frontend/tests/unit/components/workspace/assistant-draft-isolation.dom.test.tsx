import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, renderHook } from "@testing-library/react";

import { useThreadChat } from "@/components/workspace/chats/use-thread-chat";
import {
  buildComposerDraftKey,
  readComposerDraft,
  writeComposerDraft,
} from "@/core/threads/composer-draft";

let path = "/workspace/agents/finance/chats/new";
rs.mock("next/navigation", () => ({
  useParams: () => ({ thread_id: "new" }),
  usePathname: () => path,
  useSearchParams: () => new URLSearchParams(),
}));
afterEach(cleanup);

test("两个专属助手同时在新会话入口也要分配不同会话编号", () => {
  const { result, rerender } = renderHook(() => useThreadChat());
  const before = result.current.threadId;
  path = "/workspace/agents/people/chats/new";
  rerender();
  expect(result.current.isNewThread).toBe(true);
  expect(result.current.threadId).not.toBe(before);
});

test("名为 lead-agent 的专属助手不得继承自动调度草稿", () => {
  const ids = { userId: "u", threadId: "new" };
  const automatic = buildComposerDraftKey(ids);
  const dedicated = buildComposerDraftKey({ ...ids, agentName: "lead-agent" });
  const draft = { text: "原会话业务条件", skillName: "report" };
  const storage = window.sessionStorage;
  try {
    writeComposerDraft(storage, automatic, draft);
    expect(readComposerDraft(storage, dedicated)).toBeNull();
    expect(readComposerDraft(storage, automatic)?.text).toBe(draft.text);
  } finally {
    storage.removeItem(automatic);
  }
});
