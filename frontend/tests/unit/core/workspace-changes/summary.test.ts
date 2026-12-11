import { describe, expect, test } from "@rstest/core";

import {
  getChangedFileCount,
  getWorkspaceChangeBadgeLabel,
  getWorkspaceChangeLineClass,
  sortWorkspaceChanges,
} from "@/core/workspace-changes/summary";
import type {
  WorkspaceChangesResponse,
  WorkspaceFileChange,
} from "@/core/workspace-changes/types";

function makeFileChange(
  overrides: Partial<WorkspaceFileChange> &
    Pick<WorkspaceFileChange, "path" | "status">,
): WorkspaceFileChange {
  return {
    root: "workspace",
    binary: false,
    sensitive: false,
    size_before: null,
    size_after: null,
    sha256_before: null,
    sha256_after: null,
    diff: "",
    diff_truncated: false,
    diff_unavailable_reason: null,
    additions: 0,
    deletions: 0,
    symlink: false,
    symlink_target_before: null,
    symlink_target_after: null,
    ...overrides,
  };
}

const changes: WorkspaceChangesResponse = {
  available: true,
  version: 1,
  summary: {
    created: 1,
    modified: 2,
    deleted: 0,
    symlink_created: 0,
    additions: 12,
    deletions: 3,
    truncated: false,
  },
  files: [],
  limits: {},
};

describe("workspace change summary helpers", () => {
  test("counts created, modified, and deleted files", () => {
    expect(getChangedFileCount(changes.summary)).toBe(3);
  });

  test("counts a symlink replacing a file (the only change in a symlink-only run)", () => {
    // 后退: getChangedFileCount 先前的总
    // 结只创建了+修改后+被删除，所以唯一变化的跑是一串同名链接
    // 来替换一个文件(报告为 `symlink_created`,
    // 而不是 `deleted` ) 产生了一个0的倒数，工
    // 作空间的更改徽章被完全隐藏起来 -- 与表面的更改相反。
    expect(
      getChangedFileCount({
        created: 0,
        modified: 0,
        deleted: 0,
        symlink_created: 1,
        additions: 0,
        deletions: 0,
        truncated: false,
      }),
    ).toBe(1);
  });

  test("formats the compact badge label", () => {
    expect(getWorkspaceChangeBadgeLabel(changes.summary)).toBe(
      "3 files changed +12 -3",
    );
  });

  test("classifies unified diff lines", () => {
    expect(getWorkspaceChangeLineClass("+new line")).toBe("addition");
    expect(getWorkspaceChangeLineClass("-old line")).toBe("deletion");
    expect(getWorkspaceChangeLineClass("@@ -1 +1 @@")).toBe("hunk");
    expect(getWorkspaceChangeLineClass(" unchanged")).toBe("context");
    expect(getWorkspaceChangeLineClass("+++ b/file.md")).toBe("meta");
    expect(getWorkspaceChangeLineClass("--- a/file.md")).toBe("meta");
  });

  test("treats content lines beginning with +++/--- as add/remove, not meta", () => {
    expect(getWorkspaceChangeLineClass("+++foo")).toBe("addition");
    expect(getWorkspaceChangeLineClass("---bar")).toBe("deletion");
  });

  test("ranks a symlink-created entry with modified files, not before created or after deleted", () => {
    // 退缩: statusRank 以前没有 " symlink_created
    // " 条目，因此 `statusRank[left.status] - statusRank[right.status]`
    // NaN是涉及同义链接创建
    // 的文件的比较——违反Array#sort的一致合同，而不是产生确定性命令。
    const files = [
      makeFileChange({ path: "z-deleted.txt", status: "deleted" }),
      makeFileChange({ path: "m-symlink.txt", status: "symlink_created" }),
      makeFileChange({ path: "a-created.txt", status: "created" }),
    ];

    const sorted = sortWorkspaceChanges(files);

    expect(sorted.map((file) => file.path)).toEqual([
      "a-created.txt",
      "m-symlink.txt",
      "z-deleted.txt",
    ]);
  });

  test("breaks ties between modified and symlink-created entries by path", () => {
    const files = [
      makeFileChange({ path: "z.txt", status: "modified" }),
      makeFileChange({ path: "a.txt", status: "symlink_created" }),
    ];

    const sorted = sortWorkspaceChanges(files);

    expect(sorted.map((file) => file.path)).toEqual(["a.txt", "z.txt"]);
  });
});
