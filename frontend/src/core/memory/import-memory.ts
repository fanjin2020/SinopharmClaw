import type { UserMemory } from "./types";

type ContextSection = UserMemory["user"]["workContext"];
type MemoryFact = UserMemory["facts"][number];
type InvalidFactStrategy = "reject" | "drop";

const USER_SECTION_KEYS = [
  "workContext",
  "personalContext",
  "topOfMind",
  "cognitiveStyle",
] as const satisfies ReadonlyArray<keyof UserMemory["user"]>;

const HISTORY_SECTION_KEYS = [
  "recentMonths",
  "earlierContext",
  "longTermBackground",
] as const satisfies ReadonlyArray<keyof UserMemory["history"]>;

function emptySection(): ContextSection {
  return { summary: "", updatedAt: "" };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function normalizeContextSection(value: unknown): ContextSection {
  if (!isRecord(value)) {
    return emptySection();
  }

  return {
    ...value,
    summary: typeof value.summary === "string" ? value.summary : "",
    updatedAt: typeof value.updatedAt === "string" ? value.updatedAt : "",
  } as ContextSection;
}

function generateLegacyFactId(index: number): string {
  const randomUUID = globalThis.crypto?.randomUUID?.();
  return randomUUID
    ? `fact_${randomUUID.replaceAll("-", "").slice(0, 8)}`
    : `fact_legacy_${index}`;
}

function normalizeMemoryFact(value: unknown, index: number): MemoryFact | null {
  if (!isRecord(value)) {
    return null;
  }

  const content = typeof value.content === "string" ? value.content.trim() : "";
  if (!content) {
    return null;
  }

  const category =
    typeof value.category === "string" && value.category.trim()
      ? value.category.trim()
      : "context";
  const rawConfidence = value.confidence;
  const numericConfidence =
    typeof rawConfidence === "number"
      ? rawConfidence
      : typeof rawConfidence === "string" &&
          /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(rawConfidence.trim())
        ? Number(rawConfidence)
        : NaN;
  const confidence = Number.isFinite(numericConfidence)
    ? Math.min(1, Math.max(0, numericConfidence))
    : 0.5;

  const fact = {
    ...value,
    id:
      typeof value.id === "string" && value.id.trim()
        ? value.id.trim()
        : generateLegacyFactId(index),
    content,
    category,
    confidence,
    createdAt:
      typeof value.createdAt === "string" ? value.createdAt.trim() : "",
    source:
      typeof value.source === "string" && value.source.trim()
        ? value.source.trim()
        : "unknown",
  } as MemoryFact & Record<string, unknown>;

  if (
    "sourceError" in fact &&
    fact.sourceError !== null &&
    typeof fact.sourceError !== "string"
  ) {
    delete fact.sourceError;
  }

  return fact;
}

/**
 * 规范化和验证记忆 JSON (未知- UserMemory -- null.
 *
 * 规范化是添加剂:只有合同拥有的字段被验证和默认，
 * 而每个未识别字段(上层、区和每层)都经过未受破坏。
 * 前端绝不能比网关合同更窄 —
 * `MemoryResponse` 宣布了顶层 `revision`
 * 等字段，这里从白名单中重建会默默地将其删除。
 * 每一个反应都通过 `readMemoryResponse()`.
 *
 * 信封(字符串 `version` / `lastUpdated`,记录 `user`
 * / `history`,阵列 `facts` )在两个呼叫路径上都严格规
 * 定。 不可恢复的事实可以拒绝用户主动的导入，也可以被丢入背景 API 读取路径。
 */
export function normalizeMemoryPayload(
  value: unknown,
  options: { invalidFactStrategy?: InvalidFactStrategy } = {},
): UserMemory | null {
  if (
    !isRecord(value) ||
    typeof value.version !== "string" ||
    typeof value.lastUpdated !== "string" ||
    !isRecord(value.user) ||
    !isRecord(value.history) ||
    !Array.isArray(value.facts)
  ) {
    return null;
  }

  const user = value.user;
  const history = value.history;
  const invalidFactStrategy = options.invalidFactStrategy ?? "reject";
  const facts: MemoryFact[] = [];

  for (const [index, factValue] of value.facts.entries()) {
    const fact = normalizeMemoryFact(factValue, index);
    if (!fact) {
      if (invalidFactStrategy === "reject") {
        return null;
      }
      continue;
    }
    facts.push(fact);
  }

  const normalizedUser = {
    ...user,
    ...Object.fromEntries(
      USER_SECTION_KEYS.map((key) => [key, normalizeContextSection(user[key])]),
    ),
  } as unknown as UserMemory["user"];
  const normalizedHistory = {
    ...history,
    ...Object.fromEntries(
      HISTORY_SECTION_KEYS.map((key) => [
        key,
        normalizeContextSection(history[key]),
      ]),
    ),
  } as unknown as UserMemory["history"];

  return {
    ...value,
    version: value.version,
    lastUpdated: value.lastUpdated,
    user: normalizedUser,
    history: normalizedHistory,
    facts,
  } as unknown as UserMemory;
}
