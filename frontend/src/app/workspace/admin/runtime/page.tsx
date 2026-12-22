"use client";

import { RuntimePreferencesForm } from "@/components/workspace/settings/runtime-preferences";
import { useAuth } from "@/core/auth/AuthProvider";

export default function RuntimeLimitsPage() {
  const { user } = useAuth();
  return (
    <section className="max-w-2xl space-y-5">
      <h1 className="text-xl font-semibold">运行限制</h1>
      <p className="text-muted-foreground text-sm">
        {user?.system_role === "admin"
          ? "全局运行上限对所有网页账号生效。"
          : "配置本账号的单轮运行上限，取值受全局上限约束。"}
      </p>
      <div className="rounded-xl border p-5">
        <RuntimePreferencesForm section="run" />
      </div>
    </section>
  );
}
