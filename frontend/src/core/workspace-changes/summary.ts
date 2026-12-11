import type { WorkspaceChangeSummary, WorkspaceFileChange } from "./types";

export type WorkspaceChangeLineClass =
  | "addition"
  | "context"
  | "deletion"
  | "hunk"
  | "meta";

export function getChangedFileCount(summary: WorkspaceChangeSummary) {
  return (
    summary.created +
    summary.modified +
    summary.deleted +
    summary.symlink_created
  );
}

export function getWorkspaceChangeBadgeLabel(summary: WorkspaceChangeSummary) {
  const count = getChangedFileCount(summary);
  return `${count} ${count === 1 ? "file" : "files"} changed +${summary.additions} -${summary.deletions}`;
}

export function getWorkspaceChangeLineClass(
  line: string,
): WorkspaceChangeLineClass {
  // 统一diff文件头是"__" / "-",带有后缀的空间。一个
  // 赤裸的"__"-"-"的前缀也会匹配从这些序列 e.g 开始
  // 的真实内容行。 添加一行"__"foo",将其刻入为错误的元。
  if (line.startsWith("+++ ") || line.startsWith("--- ")) {
    return "meta";
  }
  if (line.startsWith("@@")) {
    return "hunk";
  }
  if (line.startsWith("+")) {
    return "addition";
  }
  if (line.startsWith("-")) {
    return "deletion";
  }
  return "context";
}

export function sortWorkspaceChanges(files: WorkspaceFileChange[]) {
  // `symlink_created` 共享被修改的军衔:这是一种截然不同的改变
  // 类型(一个取代文件的同名词),否则会像修改(参见 StatusIcon /
  // statusLabel )一样。 这个 `satisfies Record<...>`
  // 的卫队每个变体 WorkspaceChangeStatus 都有军
  // 衔，所以在不更新本表的情况下添加一个新的军衔是编译错误，而不是沉默的NaN.
  // 由无排名的查询(打破了Array#sort的订购合同).
  const statusRank = {
    created: 0,
    modified: 1,
    symlink_created: 1,
    deleted: 2,
  } satisfies Record<WorkspaceFileChange["status"], number>;

  return [...files].sort((left, right) => {
    const rankDiff = statusRank[left.status] - statusRank[right.status];
    if (rankDiff !== 0) {
      return rankDiff;
    }
    return left.path.localeCompare(right.path);
  });
}
