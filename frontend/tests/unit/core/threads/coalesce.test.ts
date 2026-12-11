import { describe, expect, it } from "@rstest/core";

import {
  decideCoalesce,
  STREAM_RENDER_COALESCE_MS,
} from "@/core/threads/hooks";

describe("decideCoalesce", () => {
  it("flushes immediately once a full interval has elapsed (leading edge)", () => {
    expect(decideCoalesce(1000, 900, 80, false)).toEqual({
      action: "flush-now",
    });
    expect(decideCoalesce(1000, 920, 80, false)).toEqual({
      action: "flush-now",
    });
  });

  it("schedules exactly one trailing flush for the interval remainder", () => {
    expect(decideCoalesce(1000, 950, 80, false)).toEqual({
      action: "schedule",
      delayMs: 30,
    });
  });

  it("waits while a trailing flush is already pending", () => {
    expect(decideCoalesce(1000, 950, 80, true)).toEqual({ action: "wait" });
  });

  it("still takes the leading edge when a late trailing flush is pending", () => {
    // 计时器在长任务后面调回队列， 因此当后继
    // 冲出仍然武装时更新可以到达间隔。 决策
    // 是现在冲出， 命令调用站点解除该计时器—
    // — 否则它会发布第二次并滑出下一个间隔。
    expect(decideCoalesce(1000, 900, 80, true)).toEqual({
      action: "flush-now",
    });
  });

  it("never delays a flush beyond the interval, unlike a debounce", () => {
    // 模拟密集流:每10ms更新一次。 A防抖会
    // 不断重设计时器，永远不起火。这里是第一次更新
    // 时的后排冲出，每次更新时都会停留在它上等。
    let lastFlush = 0;
    let pendingUntil: number | null = null;
    const flushes: number[] = [];
    for (let now = 10; now <= 400; now += 10) {
      if (pendingUntil !== null && now >= pendingUntil) {
        flushes.push(pendingUntil);
        lastFlush = pendingUntil;
        pendingUntil = null;
      }
      const decision = decideCoalesce(
        now,
        lastFlush,
        80,
        pendingUntil !== null,
      );
      if (decision.action === "flush-now") {
        flushes.push(now);
        lastFlush = now;
      } else if (decision.action === "schedule") {
        pendingUntil = now + decision.delayMs;
      }
    }
    expect(flushes.length).toBeGreaterThanOrEqual(4);
    for (let i = 1; i < flushes.length; i++) {
      const gap = flushes[i]! - flushes[i - 1]!;
      expect(gap).toBeGreaterThanOrEqual(80);
      expect(gap).toBeLessThanOrEqual(90);
    }
  });

  it("takes the leading edge when nothing has flushed yet", () => {
    // 钩子种子 lastFlush 有- 在一单曲时钟上
    // 无限，其时代为页载荷，因此一流的首次更新不得被推迟。
    expect(decideCoalesce(5, Number.NEGATIVE_INFINITY, 80, false)).toEqual({
      action: "flush-now",
    });
  });

  it("keeps the scheduled delay inside the interval", () => {
    // 持有单音钟可以产生的每个已过期值，这就是
    // 为什么呼叫站点不需要夹住超时延迟的原因。
    for (let elapsed = 0; elapsed < 80; elapsed++) {
      const decision = decideCoalesce(1000, 1000 - elapsed, 80, false);
      expect(decision.action).toBe("schedule");
      if (decision.action !== "schedule") continue;
      expect(decision.delayMs).toBeGreaterThan(0);
      expect(decision.delayMs).toBeLessThanOrEqual(80);
    }
  });

  it("exports a frame-scale default interval", () => {
    expect(STREAM_RENDER_COALESCE_MS).toBeGreaterThanOrEqual(50);
    expect(STREAM_RENDER_COALESCE_MS).toBeLessThanOrEqual(100);
  });
});
