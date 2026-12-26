"use client";

import Link from "next/link";

import { RuntimePreferencesForm } from "@/components/workspace/settings/runtime-preferences";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";

export default function RuntimeLimitsPage() {
  const { user } = useAuth();
  const isAdmin = user?.system_role === "admin";
  return (
    <section className="max-w-2xl space-y-6">
      <div className="space-y-2">
        <h1 className="text-xl font-semibold">运行限制与对话策略</h1>
        <p className="text-muted-foreground text-sm">
          {isAdmin
            ? "集中维护全局运行上限与网页聊天历史引用轮数，对所有网页账号生效。"
            : "配置本账号的单轮运行上限，取值受全局上限约束。"}
        </p>
      </div>
      <div className="space-y-3 rounded-xl border p-5">
        <h2 className="text-sm font-semibold">单轮运行上限</h2>
        <RuntimePreferencesForm section="run" />
      </div>
      {isAdmin && (
        <div className="space-y-3 rounded-xl border p-5">
          <h2 className="text-sm font-semibold">聊天历史引用轮数</h2>
          <p className="text-muted-foreground text-xs leading-5">
            留空时自动引用同一会话的相关历史；填写 1 至 500 限定最近轮数，填 0
            关闭自动引用。调度追问回溯轮数请在{" "}
            <Link className="underline" href={ADMIN_PAGES.routing}>
              智能调度中心
            </Link>{" "}
            的「策略设置」调整。
          </p>
          <RuntimePreferencesForm section="chat" />
        </div>
      )}
    </section>
  );
}
