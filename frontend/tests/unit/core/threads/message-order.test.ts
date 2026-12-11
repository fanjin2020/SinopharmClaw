import type { Message } from "@langchain/langgraph-sdk";
import { expect, test } from "@rstest/core";

import { getMessageRunId } from "@/core/messages/run-duration";
import {
  buildVisibleHistoryMessages,
  mergeRenderedMessageLedger,
  mergeMessages,
  reconcileThreadHistoryRows,
  resolveThreadTransientHistoryBridge,
  resolveTransientHistoryBridge,
} from "@/core/threads/hooks";
import {
  dedupeMessagesByIdentity,
  insertByTrustedSeq,
  MESSAGE_SEQ_KEY,
  mergeMessages as mergeMessagesFromModule,
  messageIdentity,
  trustedMessageSeq,
} from "@/core/threads/message-order";
import type { RunMessage } from "@/core/threads/types";

// mergeMessages 从钩子再出
// 厂取相容。两个名字必须解决相同的执行。
expect(mergeMessagesFromModule).toBe(mergeMessages);

function msg(
  id: string,
  type: "human" | "ai" | "tool" | "system",
  content: string,
  seq?: number,
  extra?: Record<string, unknown>,
): Message {
  return {
    id,
    type,
    content,
    ...(extra ?? {}),
    additional_kwargs: seq !== undefined ? { [MESSAGE_SEQ_KEY]: seq } : {},
  } as Message;
}

function withKwargs(
  message: Message,
  kwargs: Record<string, unknown>,
): Message {
  return {
    ...message,
    additional_kwargs: { ...message.additional_kwargs, ...kwargs },
  } as Message;
}

function row(
  runId: string,
  seq: number,
  content: Message,
  index = 0,
): RunMessage {
  return {
    run_id: runId,
    seq,
    content,
    metadata: { caller: "lead_agent" },
    created_at: `2026-09-08T00:00:${String(index).padStart(2, "0")}Z`,
  };
}

function seqsOf(messages: Message[]): unknown[] {
  return messages.map(
    (message) => message.additional_kwargs?.[MESSAGE_SEQ_KEY],
  );
}

function idsOf(messages: Message[]): (string | undefined)[] {
  return messages.map((message) => message.id);
}

test("messageIdentity collapses X and X__user and keys tools by tool_call_id", () => {
  expect(messageIdentity(msg("req-1", "human", "q"))).toBe("message:req-1");
  expect(messageIdentity(msg("req-1__user", "human", "q"))).toBe(
    "message:req-1",
  );
  // 只有人类复制品倒塌:隐藏系统提醒人们合
  // 法地再用原始的ID,并保持自己的身份。
  expect(messageIdentity(msg("req-1", "system", "reminder"))).toBe(
    "message:req-1",
  );
  expect(
    messageIdentity({
      id: "tool-own-id",
      type: "tool",
      content: "result",
      tool_call_id: "call-1",
    } as Message),
  ).toBe("tool:call-1");
});

test("trustedMessageSeq accepts only positive safe integers", () => {
  expect(trustedMessageSeq(msg("a", "ai", "x", 3))).toBe(3);
  expect(trustedMessageSeq(msg("a", "ai", "x"))).toBeUndefined();
  const invalid = [
    null,
    "7",
    Number.NaN,
    1.5,
    0,
    -2,
    Number.MAX_SAFE_INTEGER + 1,
  ];
  for (const value of invalid) {
    expect(
      trustedMessageSeq(
        withKwargs(msg("a", "ai", "x"), { [MESSAGE_SEQ_KEY]: value }),
      ),
      `seq=${String(value)}`,
    ).toBeUndefined();
  }
});

test("live content refresh without seq preserves seq, run_id, and turn_duration", () => {
  const history = [
    withKwargs(
      {
        ...msg("h1", "human", "question", 1),
        run_id: "run-1",
      } as unknown as Message,
      { turn_duration: 42 },
    ),
    msg("a1", "ai", "draft", 2),
  ];
  const live = [msg("h1", "human", "question"), msg("a1", "ai", "final")];

  const merged = mergeMessages(history, live, []);

  expect(idsOf(merged)).toEqual(["h1", "a1"]);
  expect(merged.map((message) => message.content)).toEqual([
    "question",
    "final",
  ]);
  expect(seqsOf(merged)).toEqual([1, 2]);
  expect(getMessageRunId(merged[0]!)).toBe("run-1");
  expect(merged[0]!.additional_kwargs?.turn_duration).toBe(42);
});

test("hidden control copy never overwrites the visible human or its position", () => {
  // DynamicContextMiddleware 生成隐藏的
  // SystemMessage(id=X) 和可见的 HumanMessage
  // (id=X__user)。处理后只保留一条带可信位置的可见消息。
  const hiddenControl = withKwargs(msg("req-1", "system", "reminder", 4), {
    hide_from_ui: true,
  });
  const visibleHuman = msg("req-1__user", "human", "real question", 5);

  const merged = mergeMessages(
    [visibleHuman],
    [hiddenControl, msg("req-1__user", "human", "real question")],
    [],
  );

  expect(idsOf(merged)).toEqual(["req-1__user"]);
  // 幸存的信息是可见的人类——永远不隐藏的控
  // 制——隐藏的提醒的更早行不会拖走它可见的。
  // position.
  expect(merged[0]!.type).toBe("human");
  expect(merged[0]!.additional_kwargs?.[MESSAGE_SEQ_KEY]).toBe(5);
});

test("tool results dedupe by tool_call_id and keep the known position", () => {
  const historyTool = {
    id: "tool-old-row",
    type: "tool",
    content: "partial",
    tool_call_id: "call-1",
    additional_kwargs: { [MESSAGE_SEQ_KEY]: 6 },
  } as Message;
  const liveTool = {
    id: "tool-new-row",
    type: "tool",
    content: "complete",
    tool_call_id: "call-1",
  } as Message;

  const merged = mergeMessages(
    [msg("h1", "human", "q", 5), historyTool],
    [msg("h1", "human", "q"), liveTool],
    [],
  );

  expect(merged).toHaveLength(2);
  const tool = merged.find((message) => message.type === "tool")!;
  expect(tool.content).toBe("complete");
  expect(tool.tool_call_id).toBe("call-1");
  expect(tool.additional_kwargs?.[MESSAGE_SEQ_KEY]).toBe(6);
});

test("invalid seq values never overwrite a trusted position or break the merge", () => {
  const invalid = [null, "7", Number.NaN, 1.5, Number.MAX_SAFE_INTEGER + 1];
  for (const bad of invalid) {
    const history = [msg("h1", "human", "q", 3), msg("a1", "ai", "a", 4)];
    const live = [
      withKwargs(msg("h1", "human", "q"), { [MESSAGE_SEQ_KEY]: bad }),
      withKwargs(msg("a1", "ai", "a2"), { [MESSAGE_SEQ_KEY]: bad }),
    ];
    const merged = mergeMessages(history, live, []);
    expect(idsOf(merged), `seq=${String(bad)}`).toEqual(["h1", "a1"]);
    expect(seqsOf(merged), `seq=${String(bad)}`).toEqual([3, 4]);
    expect(merged[1]!.content).toBe("a2");
  }
});

test("a live-only message with seq fills the window-internal gap (1,3,5 + 2,5)", () => {
  const history = [
    msg("h1", "human", "first", 1),
    msg("a1", "ai", "second", 3),
    msg("a2", "ai", "last", 5),
  ];
  const live = [msg("h2", "human", "middle", 2), msg("a2", "ai", "last", 5)];

  expect(seqsOf(mergeMessages(history, live, []))).toEqual([1, 2, 3, 5]);
});

test("seq positions merge even when the two sides share no identity", () => {
  const history = [
    msg("old-1", "human", "old q", 10),
    msg("old-2", "ai", "old a", 11),
  ];
  const live = [
    msg("rescued", "human", "rescued turn", 2),
    msg("tail-step", "ai", "streaming step"),
  ];

  const merged = mergeMessages(history, live, []);

  expect(idsOf(merged)).toEqual(["rescued", "old-1", "old-2", "tail-step"]);
});

test("two no-seq segments between known anchors keep their internal order", () => {
  const history = [msg("h1", "human", "q1", 1), msg("a9", "ai", "a9", 9)];
  const live = [
    msg("h1", "human", "q1"),
    msg("s1", "ai", "step 1"),
    msg("s2", "tool", "step 2"),
    msg("a9", "ai", "a9"),
    msg("s3", "ai", "step 3"),
    msg("s4", "ai", "step 4"),
  ];

  const merged = mergeMessages(history, live, []);

  expect(idsOf(merged)).toEqual(["h1", "s1", "s2", "a9", "s3", "s4"]);
});

test("repeated feed updates keep latest content at the earliest visible position", () => {
  // 身份的真实的feed形状由几个运行事件持续: 同一
  // 消息id占据多行。 后端解决了这样的身份到最早的
  // feed位置 get_message_seqs,
  // 因此可见副本必须携带最新内容并有最早期的后继内容。
  const rows = [
    row("run-1", 1, msg("h1", "human", "question"), 0),
    row("run-1", 2, msg("a1", "ai", "first draft"), 1),
    row("run-1", 3, msg("a1", "ai", "updated answer"), 2),
  ];

  const visible = buildVisibleHistoryMessages(rows, new Set());

  expect(visible.map((message) => message.content)).toEqual([
    "question",
    "updated answer",
  ]);
  expect(seqsOf(visible)).toEqual([1, 2]);
});

test("a hidden control row does not contribute the visible position", () => {
  const hiddenRow = row(
    "run-1",
    2,
    withKwargs(msg("req-1", "system", "reminder"), { hide_from_ui: true }),
    0,
  );
  const visibleRow = row("run-1", 5, msg("req-1__user", "human", "q"), 1);

  const visible = buildVisibleHistoryMessages(
    [visibleRow, hiddenRow],
    new Set(),
  );

  expect(visible).toHaveLength(1);
  expect(visible[0]!.type).toBe("human");
  // Earlyest * 可见* 行胜。 隐藏
  // 控制副本在后2 时不得将用户消息向前拉出。
  expect(visible[0]!.additional_kwargs?.[MESSAGE_SEQ_KEY]).toBe(5);
});

test("an established seq order is never reversed by a conflicting live order", () => {
  const history = [msg("h1", "human", "q", 1), msg("a1", "ai", "a", 2)];
  // 活用倒序方式传递相同身份:
  // 骨架保留服务器所定位的序列。
  const live = [msg("a1", "ai", "a", 2), msg("h1", "human", "q", 1)];

  expect(seqsOf(mergeMessages(history, live, []))).toEqual([1, 2]);
});

test("merging is idempotent and insensitive to duplicate redelivery order", () => {
  const history = [
    msg("h1", "human", "q1", 1),
    msg("a1", "ai", "a1", 2),
    msg("h2", "human", "q2", 4),
  ];
  const live = [msg("a2", "ai", "a2 streaming", 5), msg("h2", "human", "q2")];
  const optimistic = [msg("opt-1", "human", "draft")];

  const once = mergeMessages(history, live, optimistic);
  const twice = mergeMessages(once, live, optimistic);
  expect(idsOf(twice)).toEqual(idsOf(once));
  expect(seqsOf(twice)).toEqual(seqsOf(once));

  // 以不同顺序发送的同一种定型信息会与同一
  // 种顺序相汇合(乐观尾巴保持到来顺序).
  const reordered = mergeMessages(
    [...history].reverse(),
    [...live].reverse(),
    optimistic,
  );
  expect(idsOf(reordered)).toEqual(idsOf(once));
});

test("mergeMessages never mutates its inputs", () => {
  const history = [msg("h1", "human", "q", 1)];
  const live = [msg("h1", "human", "q"), msg("a1", "ai", "a")];
  const historySnapshot = JSON.stringify(history);
  const liveSnapshot = JSON.stringify(live);

  mergeMessages(history, live, []);

  expect(JSON.stringify(history)).toBe(historySnapshot);
  expect(JSON.stringify(live)).toBe(liveSnapshot);
});

test("two compactions with a moving window keep visible identities and never revive superseded runs", () => {
  // 转一和二转成。收缩 1 保留了尾部。页窗口会移动;
  // 紧凑2起火。在两个周期中，每个显示的身
  // 份都依次上升，被取代的跑道都隐藏在后面。
  const supersededRun = "run-old";
  const rows = [
    row(supersededRun, 1, msg("h-old", "human", "superseded question"), 0),
    row(supersededRun, 2, msg("a-old", "ai", "superseded answer"), 1),
    row("run-2", 3, msg("h1", "human", "q1"), 2),
    row("run-2", 4, msg("a1", "ai", "a1"), 3),
    row("run-3", 5, msg("h2", "human", "q2"), 4),
    row("run-3", 6, msg("a2", "ai", "a2"), 5),
  ];
  const history = buildVisibleHistoryMessages(rows, new Set([supersededRun]));
  expect(idsOf(history)).toEqual(["h1", "a1", "h2", "a2"]);

  // 第一紧凑:活出窗口只保留了最近的尾巴。
  const firstLedger = mergeRenderedMessageLedger([], history);
  const firstCompactionLive = [msg("h2", "human", "q2"), msg("a2", "ai", "a2")];
  const afterFirst = mergeMessages(history, firstCompactionLive, []);
  expect(idsOf(afterFirst)).toEqual(["h1", "a1", "h2", "a2"]);

  // 窗口移动:刷新后页面不再能到达第
  // 1个转弯，提供分类账仍然锁定它。
  const movedWindow = [msg("h2", "human", "q2", 5), msg("a2", "ai", "a2", 6)];
  const ledger = mergeRenderedMessageLedger(firstLedger, movedWindow);
  // 第二收缩再次去除所有东西。分类账外加新鲜的
  // 窗口仍必须重建完整的可见对话，以保持有序。
  const afterSecond = mergeMessages(ledger, movedWindow, []);
  expect(idsOf(afterSecond)).toEqual(["h1", "a1", "h2", "a2"]);
  expect(seqsOf(afterSecond)).toEqual([3, 4, 5, 6]);
  // 被取代的行再也不会出现，尽管分类账上没有看到它们。
  expect(idsOf(afterSecond)).not.toContain("h-old");
  expect(idsOf(afterSecond)).not.toContain("a-old");
});

test("bridge resolution never inherits positions across threads", () => {
  const historyB = [msg("hb", "human", "thread B question", 1)];
  const transientA = [msg("ha", "human", "thread A rescued", 7)];

  // 错误的线条桥被直接拒绝， 或被取消。
  expect(
    resolveThreadTransientHistoryBridge(
      historyB,
      transientA,
      "thread-a",
      "thread-b",
    ),
  ).toBe(historyB);
});

test("bridge places a rescued message with trusted seq inside the loaded window", () => {
  const history = [msg("h1", "human", "q1", 1), msg("a1", "ai", "a1", 3)];
  const rescued = [msg("mid", "ai", "rescued step", 2)];

  const resolved = resolveTransientHistoryBridge(history, rescued);

  expect(idsOf(resolved)).toEqual(["h1", "mid", "a1"]);
  expect(seqsOf(resolved)).toEqual([1, 2, 3]);
});

test("insertByTrustedSeq keeps the tail for positions beyond every known seq", () => {
  const base = [msg("h1", "human", "q", 1), msg("a1", "ai", "a", 2)];
  const positioned = [msg("new", "ai", "late", 9)];
  expect(idsOf(insertByTrustedSeq(base, positioned))).toEqual([
    "h1",
    "a1",
    "new",
  ]);
  expect(insertByTrustedSeq(base, [])).toBe(base);
});

test("dedupeMessagesByIdentity keeps the last visible copy per identity", () => {
  const hidden = withKwargs(msg("x", "human", "hidden"), {
    hide_from_ui: true,
  });
  const visible = msg("x", "human", "visible");
  expect(dedupeMessagesByIdentity([hidden, visible])).toEqual([visible]);
});

test("a seq carried only by a hidden control copy still positions its visible twin", () => {
  // 回退路径:没有 * 可见* 身份副本带有后
  // 缀， 因此隐藏控制副本的有效后缀是唯一值得
  // 信赖的位置。 使用它将可见的双子保留在骨架
  // 内而不是丢入未定位的尾巴。 带有自有后缀的
  // 可见副本会取胜(上面隐藏控制测试覆盖了)。
  const hiddenControl = withKwargs(msg("m1", "system", "control", 2), {
    hide_from_ui: true,
  });
  const history = [
    msg("h0", "human", "q", 1),
    hiddenControl,
    msg("a3", "ai", "tail", 3),
  ];
  const live = [msg("m1", "ai", "visible twin")];

  const merged = mergeMessages(history, live, []);

  expect(idsOf(merged)).toEqual(["h0", "m1", "a3"]);
  expect(seqsOf(merged)).toEqual([1, 2, 3]);
  expect(merged[1]!.content).toBe("visible twin");
});

test("live-only sequenced results anchor preceding unsequenced steps", () => {
  const start = msg("start", "human", "start", 1);
  const end = msg("end", "ai", "end", 9);
  const step = msg("step", "ai", "step");
  const result = msg("result", "ai", "result", 3);
  expect(
    idsOf(mergeMessages([start, end], [start, step, result, end], [])),
  ).toEqual(["start", "step", "result", "end"]);
});

test.each([true, false])(
  "live-only sequenced results anchor trailing steps (shared identity: %s)",
  (shared) => {
    const start = msg("start", "human", "start", 1);
    const end = msg("end", "ai", "end", 9);
    const before = msg("before", "ai", "preceding step");
    const result = msg("result", "ai", "result", 3);
    const after = msg("after", "ai", "following step");
    const last = msg("last", "ai", "last step");
    const optimistic = msg("optimistic", "human", "next question");
    const live = [...(shared ? [start] : []), before, result, after, last];

    expect(idsOf(mergeMessages([start, end], live, [optimistic]))).toEqual([
      "start",
      "before",
      "result",
      "after",
      "last",
      "end",
      "optimistic",
    ]);
  },
);

test("a later shared anchor ends the live-only result's trailing segment", () => {
  const start = msg("start", "human", "start", 1);
  const result = msg("result", "ai", "result", 3);
  const shared = msg("shared", "ai", "shared", 5);
  const end = msg("end", "ai", "end", 9);
  const after = msg("after", "ai", "new step");

  expect(
    idsOf(
      mergeMessages([start, shared, end], [start, result, shared, after], []),
    ),
  ).toEqual(["start", "result", "shared", "end", "after"]);
});

test.each([2, 9])(
  "bridge preserves an unrendered prefix before a rescued seq anchor (history ends at %s)",
  (endSeq) => {
    const start = msg("old-start", "human", "old question", 1);
    const end = msg("old-end", "ai", "old answer", endSeq);
    const step = msg("step", "ai", "not rendered before compaction");
    const result = msg("result", "ai", "persisted result", 3);
    // 收缩可以在 React 下架前捕捉
    // 到这些消息，而犬科历史仍然缺乏两者。
    const resolved = resolveTransientHistoryBridge(
      [start, end],
      [step, result],
    );
    const expected =
      endSeq < 3 ? [start, end, step, result] : [start, step, result, end];

    expect(resolved).toEqual(expected);
    expect(mergeMessages(resolved, [], [])).toEqual(expected);
    // 一旦历史赶上， 犬科内容获胜没有重复。
    expect(resolveTransientHistoryBridge(expected, [step, result])).toBe(
      expected,
    );
  },
);

test("a rescued seq anchor preserves following steps before the first loaded anchor", () => {
  const start = msg("start", "human", "old question", 1);
  const end = msg("end", "ai", "old answer", 9);
  const before = msg("before", "ai", "preceding step");
  const result = msg("result", "ai", "persisted result", 3);
  const after = msg("after", "ai", "following step");

  expect(
    resolveTransientHistoryBridge([start, end], [before, result, after, end]),
  ).toEqual([start, before, result, after, end]);
});

test.each(["before", "after"] as const)(
  "bridge keeps an unsequenced step %s its rescued sequenced neighbor",
  (side) => {
    const start = msg("start", "human", "start", 1);
    const end = msg("end", "ai", "end", 9);
    const step = msg("step", "ai", "step");
    const result = msg("result", "ai", "result", 3);
    const rescued = side === "before" ? [step, result] : [result, step];
    const previous = [start, ...rescued, end];
    const order = previous.map((message) => messageIdentity(message)!);
    const resolved = resolveTransientHistoryBridge(
      [start, end],
      rescued,
      order,
      order,
    );
    expect(idsOf(resolved)).toEqual(idsOf(previous));
    expect(idsOf(mergeMessages(resolved, [], []))).toEqual(idsOf(previous));
  },
);

test("reconcile anchors a re-persisted message at its earliest seq", () => {
  // 同样的跑步，相同的消息id,在后期的日记下
  // 被再活化了，而更老一行只活在所保留的快照中。
  const previousRows = [row("r1", 95, msg("m1", "ai", "partial"))];
  const currentRows = [row("r1", 130, msg("m1", "ai", "final"))];

  const reconciled = reconcileThreadHistoryRows(
    previousRows,
    currentRows,
    false,
  );

  expect(reconciled).toHaveLength(1);
  // 最早的seq-wins:重
  // 覆更新不得将消息推向会话尾。
  expect(reconciled[0]!.seq).toBe(95);
  // 内容与最新副本相汇合。
  expect(reconciled[0]!.content).toBe(currentRows[0]!.content);

  const visible = buildVisibleHistoryMessages(reconciled, new Set());
  expect(visible).toHaveLength(1);
  expect(visible[0]!.additional_kwargs?.[MESSAGE_SEQ_KEY]).toBe(95);
  expect(visible[0]!.content).toBe("final");
});

test("reconcile still converges content for same-seq refreshed copies", () => {
  const previousRows = [row("r1", 95, msg("m1", "ai", "partial"))];
  const currentRows = [row("r1", 95, msg("m1", "ai", "final"))];

  const reconciled = reconcileThreadHistoryRows(
    previousRows,
    currentRows,
    false,
  );

  expect(reconciled).toHaveLength(1);
  expect(reconciled[0]!.seq).toBe(95);
  expect(reconciled[0]!.content).toBe(currentRows[0]!.content);
});

test.each([false, true])(
  "reconcile prefers the earliest visible row over a hidden control copy (complete=%s)",
  (isAuthoritativeComplete) => {
    const hidden = row(
      "r1",
      90,
      withKwargs(msg("req-1", "system", "reminder"), {
        hide_from_ui: true,
      }),
    );
    const middle = row("r1", 95, msg("m1", "ai", "earlier answer"));
    const visible = row("r1", 100, msg("req-1__user", "human", "question"));
    const refreshed = row(
      "r1",
      130,
      msg("req-1__user", "human", "updated question"),
    );
    const previousRows = [hidden, middle, visible];

    const reconciled = reconcileThreadHistoryRows(
      previousRows,
      [...previousRows, refreshed],
      isAuthoritativeComplete,
    );

    const human = reconciled.find((entry) => entry.content.type === "human")!;
    expect(human.seq).toBe(100);
    expect(human.content).toBe(refreshed.content);
    const messages = buildVisibleHistoryMessages(reconciled, new Set());
    expect(idsOf(messages)).toEqual(["m1", "req-1__user"]);
    expect(seqsOf(messages)).toEqual([95, 100]);
  },
);

test("reconcile falls back to the earliest hidden row when no visible copy exists", () => {
  const hidden = (content: string) =>
    withKwargs(msg("control", "system", content), { hide_from_ui: true });
  const previous = row("r1", 90, hidden("original reminder"));
  const refreshed = row("r1", 130, hidden("updated reminder"));

  const reconciled = reconcileThreadHistoryRows([previous], [refreshed], false);

  expect(reconciled).toHaveLength(1);
  expect(reconciled[0]!.seq).toBe(90);
  expect(reconciled[0]!.content).toBe(refreshed.content);
  expect(reconciled[0]!.content.additional_kwargs?.hide_from_ui).toBe(true);
});

test("reconcile sorts re-anchored rows and preserves a stable retained snapshot", () => {
  const original = row("r1", 95, msg("a1", "ai", "partial"));
  const middle = row("r1", 100, msg("m1", "ai", "middle"));
  const refreshed = row("r1", 130, msg("a1", "ai", "final"));
  const currentRows = [middle, refreshed];

  const reconciled = reconcileThreadHistoryRows(
    [original, middle],
    currentRows,
    false,
  );

  expect(reconciled.map((entry) => entry.seq)).toEqual([95, 100]);
  expect(reconciled[0]!.content).toBe(refreshed.content);
  expect(reconciled[1]).toBe(middle);
  expect(
    buildVisibleHistoryMessages(reconciled, new Set()).map(
      (entry) => entry.content,
    ),
  ).toEqual(["final", "middle"]);
  // 在取出稳定输出快捷键之前， 比较排序的行。
  expect(reconcileThreadHistoryRows(reconciled, currentRows, false)).toBe(
    reconciled,
  );
});
