import { afterEach, expect, test } from "@rstest/core";
import { cleanup, render } from "@testing-library/react";
import { useLayoutEffect, StrictMode } from "react";

import {
  stageProjectAttachment,
  useStagedProjectAttachments,
} from "@/core/projects/composer-attach";
import type { AttachProjectDocumentResult } from "@/core/projects/types";

const ATTACHMENT: AttachProjectDocumentResult = {
  filename: "roadmap.md",
  size_bytes: 2048,
  virtual_path: "/mnt/user-data/uploads/roadmap.md",
  artifact_url:
    "/api/threads/thread-1/artifacts/mnt/user-data/uploads/roadmap.md",
};

const OTHER: AttachProjectDocumentResult = {
  filename: "notes.txt",
  size_bytes: 128,
  virtual_path: "/mnt/user-data/uploads/notes.txt",
  artifact_url:
    "/api/threads/thread-1/artifacts/mnt/user-data/uploads/notes.txt",
};

// 最新钩状状态， 暴露在没有 DOM 表面的断言下。
// 探测器保持了测试夹具可被达到， 这样测试可以像作曲家的
// 芯片按钮和 onSent 回调时一样驱动清除/清除。
const observed: {
  current: AttachProjectDocumentResult[];
  set: (value: AttachProjectDocumentResult[]) => void;
} = {
  current: [],
  set: () => {
    throw new Error("composer probe not mounted");
  },
};

function ComposerProbe({ threadId }: { threadId: string }) {
  const [attachments, setAttachments] = useStagedProjectAttachments(threadId);
  useLayoutEffect(() => {
    observed.current = attachments;
    observed.set = setAttachments;
  });
  return null;
}

afterEach(() => {
  cleanup();
  observed.current = [];
  observed.set = () => {
    throw new Error("composer probe not mounted");
  };
  window.sessionStorage.clear();
});

// StrictMode 双进取挂载效果( mount - >
// cleanup - > re- run)。 尚未完成的列表会被载入，
// 没有任何消耗步骤， 因此重放会重新应用相同的状态， 而不是重置它。
test("a Strict-Mode effect replay keeps the pending attachment", () => {
  stageProjectAttachment("thread-1", ATTACHMENT);

  render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );

  expect(observed.current).toEqual([ATTACHMENT]);
});

test("a remount (navigation or reload) re-reads every pending attachment", () => {
  stageProjectAttachment("thread-1", ATTACHMENT);

  const first = render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([ATTACHMENT]);

  // 导航移出作曲家。从工程页面中将
  // 第二个文档附加到同一待决列表。
  first.unmount();
  stageProjectAttachment("thread-1", OTHER);

  render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([ATTACHMENT, OTHER]);
});

test("switching threads shows that thread's own pending list", () => {
  stageProjectAttachment("thread-1", ATTACHMENT);

  const { rerender } = render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([ATTACHMENT]);

  // 新会话没有待入:旧芯片不得漏出横出。
  rerender(
    <StrictMode>
      <ComposerProbe threadId="thread-2" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([]);

  // 开关上取出新会话的待填入。
  stageProjectAttachment("thread-3", OTHER);
  rerender(
    <StrictMode>
      <ComposerProbe threadId="thread-3" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([OTHER]);
});

test("removing one chip persists the remaining pending attachments", () => {
  stageProjectAttachment("thread-1", ATTACHMENT);
  stageProjectAttachment("thread-1", OTHER);

  const { unmount } = render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  observed.set([ATTACHMENT]);
  unmount();

  expect(
    window.sessionStorage.getItem("deerflow.project-attachment.thread-1"),
  ).toBe(JSON.stringify([ATTACHMENT]));

  render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([ATTACHMENT]);
});

test("clearing after a successful send drops the pending list for good", () => {
  stageProjectAttachment("thread-1", ATTACHMENT);

  const { unmount } = render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  observed.set([]);
  unmount();

  expect(
    window.sessionStorage.getItem("deerflow.project-attachment.thread-1"),
  ).toBeNull();

  render(
    <StrictMode>
      <ComposerProbe threadId="thread-1" />
    </StrictMode>,
  );
  expect(observed.current).toEqual([]);
});
