import { readFileSync } from "node:fs";

import type { Locator, Page } from "@playwright/test";

import type {
  MockScheduledTask,
  MockScheduledTaskRun,
  MockThread,
} from "./mock-api";

/**
 * 现场录制的收录取自 PR1 运行于 DeepSeek Flash上的(
 * demo data,虚构名称。见每个文件的 `_provenance` ):
 * - `minute`:zh聊天会创建每分钟的核对表任务。运行 1会找
 *   到两个开放项目，运行 2会找到已完成的列表，而智能体会暂停任务。
 * - `weekday`:zh聊天创造出一日一班的任务，运行审判，
 *   将其移动到每天10:00,暂停并恢复，全部是同一项任务。
 * 对话是中文。在两个地方的规格 UI 都运行在他们上面。
 */
export type LiveTake = {
  task: MockScheduledTask;
  runs: MockScheduledTaskRun[];
  chatThread: MockThread;
  runThread?: MockThread;
};

export function liveTake(take: "minute" | "weekday"): LiveTake {
  const { task, runs, chatThread, runThread } = JSON.parse(
    readFileSync(
      new URL(`../fixtures/scheduled/live-${take}.json`, import.meta.url),
      "utf8",
    ),
  ) as LiveTake;
  return { task, runs, chatThread, ...(runThread ? { runThread } : {}) };
}

/** 现场直播需要它经常进行的谈话。 */
export function liveMinuteTake(): LiveTake & { runThread: MockThread } {
  const take = liveTake("minute");
  if (!take.runThread) {
    throw new Error("live-minute.json has no runThread");
  }
  return take as LiveTake & { runThread: MockThread };
}

export const LOCALES = ["en", "zh"] as const;

export async function setLocaleCookie(page: Page, lang: "en" | "zh") {
  await page.context().addCookies([
    {
      name: "locale",
      value: lang === "zh" ? "zh-CN" : "en-US",
      url: "http://localhost:3000",
    },
  ]);
}

/** 开放式聊天的信息区域(不包括侧边栏会话标题). */
export function conversation(page: Page): Locator {
  return page.locator(
    '[data-testid^="workspace-chats-"][data-testid$="-chat"] main',
  );
}
