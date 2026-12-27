import type { SkillHistorySnapshot } from "./api";

export function restorableVersions(snapshot: SkillHistorySnapshot) {
  // 接口接受按时间升序的原始下标，筛选或倒序后仍须提交该下标。
  return snapshot.history
    .flatMap((record, index) =>
      (record.file_path ?? "SKILL.md") === "SKILL.md" &&
      record.scanner?.decision !== "block" &&
      typeof record.prev_content === "string"
        ? [
            {
              index,
              content: record.prev_content,
              ts: record.ts,
              rollback: record.action === "rollback",
            },
          ]
        : [],
    )
    .reverse();
}

// 逐行比较当前版本和恢复目标。超出矩阵预算时完整展示两块正文，
// 避免对大文件产生过多 DOM 节点或分配与文件长度平方成正比的内存。
export function skillDocumentDiff(current: string, target: string) {
  if (current.length + target.length > 500_000) {
    return ["− " + current, "+ " + target];
  }
  const a = current.split("\n");
  const b = target.split("\n");
  const width = b.length + 1;
  const cells = (a.length + 1) * width;
  if (cells > 500_000 || a.length + b.length > 4000) {
    return ["− " + a.join("\n− "), "+ " + b.join("\n+ ")];
  }
  const lengths = new Uint32Array(cells);
  for (let i = a.length - 1; i >= 0; --i) {
    for (let j = b.length - 1; j >= 0; --j) {
      const pos = i * width + j;
      lengths[pos] =
        a[i] === b[j]
          ? 1 + lengths[pos + width + 1]!
          : Math.max(lengths[pos + width]!, lengths[pos + 1]!);
    }
  }

  const lines: string[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    const pos = i * width + j;
    if (i < a.length && j < b.length && a[i] === b[j]) {
      lines.push("  " + a[i++]);
      ++j;
    } else if (
      j === b.length ||
      (i < a.length && lengths[pos + width]! >= lengths[pos + 1]!)
    ) {
      lines.push("− " + a[i++]);
    } else {
      lines.push("+ " + b[j++]);
    }
  }
  return lines;
}
