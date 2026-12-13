"use client";
import { RuntimePreferencesForm } from "@/components/workspace/settings/runtime-preferences";

export default function ChatContext() {
  return (
    <section className="max-w-2xl space-y-5">
      <h1 className="text-xl font-semibold">聊天上下文</h1>
      <p className="text-muted-foreground text-sm leading-6">
        作用于所有网页账号，从下一轮生效。留空时自动引用同一会话的相关历史，不设固定轮数。填写
        1 至 500 可限定最近轮数，填 0 关闭自动引用。提问次数不受此项限制。
      </p>
      <div className="rounded-xl border p-5">
        <RuntimePreferencesForm section="chat" />
      </div>
      <p className="text-muted-foreground text-sm leading-6">
        模型可读取的内容仍受长度限制。人力统计只带入必要条件，按当前账号权限重新查数。智能体单独关闭连续追问时，以关闭为准。
      </p>
    </section>
  );
}
