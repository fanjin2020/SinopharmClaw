import { normalizeMemoryPayload } from "./import-memory";
import type { UserMemory } from "./types";

/** 规范化 API /导入有效载荷(未知)- UserMemory。如果无效，则投掷。 */
export function normalizeUserMemory(value: unknown): UserMemory {
  const normalized = normalizeMemoryPayload(value, {
    invalidFactStrategy: "drop",
  });
  if (!normalized) {
    throw new Error("Invalid memory payload");
  }
  return normalized;
}
