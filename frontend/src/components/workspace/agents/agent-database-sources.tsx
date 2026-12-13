"use client";

import Link from "next/link";

import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";

export function AgentDatabaseSources({ value }: { value: string[] }) {
  const { user } = useAuth();
  if (user?.system_role !== "admin") return null;
  return (
    <div className="space-y-1 rounded-md border p-3 text-sm">
      <div className="flex items-center justify-between">
        <strong>系统应用</strong>
        <Link
          className="text-primary underline"
          href={ADMIN_PAGES.applications}
        >
          配置应用与数据源
        </Link>
      </div>
      <p className="text-muted-foreground text-xs">
        {value.length
          ? "本智能体按所属应用的成员、角色和当前账号的公司范围取数。"
          : "请在系统应用管理中选择应用，勾选此智能体后保存。"}
      </p>
    </div>
  );
}
