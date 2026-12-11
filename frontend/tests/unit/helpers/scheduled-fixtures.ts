import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import type { Message } from "@langchain/langgraph-sdk";

import type {
  ScheduledTask,
  ScheduledTaskRun,
} from "@/core/scheduled-tasks/types";

/**
 * 现场录制聊天/运行行走测试夹具与《京都议定书》 Playwright 规格( N)
 * `tests/e2e/fixtures/scheduled/live-*.json`,
 * 记录在 DeepSeek 闪光在 PR1 接受运行。 演示数据， 虚构名称 :
 * - `weekday-chat`:创建(在a read_file 后),试运行，编辑，暂停，恢复;
 * - `minute-chat`: 创建每分钟任务(a后 read_file );
 * - `minute-run`:预定运行2,读取文件并停止任务。
 */
export type ScheduledThreadFixture = {
  thread_id: string;
  title: string;
  updated_at: string;
  messages: Message[];
};

const LIVE_THREADS = {
  "weekday-chat": ["live-weekday.json", "chatThread"],
  "minute-chat": ["live-minute.json", "chatThread"],
  "minute-run": ["live-minute.json", "runThread"],
} as const;

function liveBundle(file: string): Record<string, unknown> {
  return JSON.parse(
    readFileSync(
      resolve(__dirname, `../../e2e/fixtures/scheduled/${file}`),
      "utf-8",
    ),
  ) as Record<string, unknown>;
}

/** 每分钟一次的现场任务(由跑道2跑道智能体停放),以及跑道，最先更新。 */
export function loadLiveMinuteTask(): {
  task: ScheduledTask;
  runs: ScheduledTaskRun[];
} {
  const bundle = liveBundle("live-minute.json");
  return {
    task: bundle.task as ScheduledTask,
    runs: bundle.runs as ScheduledTaskRun[],
  };
}

export function loadScheduledThread(
  name: keyof typeof LIVE_THREADS,
): ScheduledThreadFixture {
  const [file, key] = LIVE_THREADS[name];
  return liveBundle(file)[key] as ScheduledThreadFixture;
}

export const SCHEDULED_GOAL_NOTES_CONTRACT = JSON.parse(
  readFileSync(
    resolve(
      __dirname,
      "../../../../contracts/scheduled_goal_notes_contract.json",
    ),
    "utf-8",
  ),
) as { scheduled_origin_key: string };

/**
 * 同样的会话随着预定的发布而变成了普通的
 * 用户信息，因为"行为像正常的转会"比较。
 */
export function withOrdinaryHumanTurn(messages: Message[]): Message[] {
  return messages.map((message) =>
    message.type === "human"
      ? ({
          ...message,
          content: "Check the checklist",
          additional_kwargs: {},
        } as Message)
      : message,
  );
}
