import type { UserMemory } from "@/core/memory/types";

/** 后遗症出口形状在 user.cognitiveStyle 之前就已存在 PR #3182. */
export function legacyMemoryWithoutCognitiveStyle(): Omit<
  UserMemory,
  "user"
> & {
  user: Omit<UserMemory["user"], "cognitiveStyle"> & {
    workContext: UserMemory["user"]["workContext"];
    personalContext: UserMemory["user"]["personalContext"];
    topOfMind: UserMemory["user"]["topOfMind"];
  };
} {
  return {
    version: "1.0",
    lastUpdated: "2026-01-01T00:00:00Z",
    user: {
      workContext: {
        summary: "Works on Sinopharm",
        updatedAt: "2026-01-01T00:00:00Z",
      },
      personalContext: { summary: "", updatedAt: "" },
      topOfMind: { summary: "Memory import compatibility", updatedAt: "" },
    },
    history: {
      recentMonths: { summary: "", updatedAt: "" },
      earlierContext: { summary: "", updatedAt: "" },
      longTermBackground: { summary: "", updatedAt: "" },
    },
    facts: [],
  };
}

/** 其事实在出自身份和来源/时间戳元数据之前的遗产请求数据。 */
export function legacyMemoryWithIncompleteFacts() {
  return {
    ...legacyMemoryWithoutCognitiveStyle(),
    facts: [
      {
        content: "User prefers conclusions first.",
        category: "cognitive",
      },
    ],
  };
}
