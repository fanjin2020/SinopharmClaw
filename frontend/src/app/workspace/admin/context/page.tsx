"use client";
import Link from "next/link";

import { RuntimePreferencesForm } from "@/components/workspace/settings/runtime-preferences";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";

export default function ChatContext() {
  return (
    <section className="max-w-2xl space-y-5">
      <h1 className="text-xl font-semibold">聊天历史引用轮数</h1>
      <p className="text-muted-foreground text-sm leading-6">
        作用于所有网页账号，从下一轮生效。留空时自动引用同一会话的相关历史，不设固定轮数。填写
        1 至 500 可限定最近轮数，填 0 关闭自动引用。提问次数不受此项限制。
      </p>
      <div className="rounded-xl border p-5">
        <RuntimePreferencesForm section="chat" />
      </div>
      <p className="text-muted-foreground text-sm leading-6">
        智能体关闭「智能体连续对话」时停止自动承接前文。「调度追问回溯轮数」控制调度器回看多少轮，可在
        <Link className="underline" href={ADMIN_PAGES.routing}>
          智能调度中心
        </Link>
        的「策略设置」调整。
      </p>
    </section>
  );
}
