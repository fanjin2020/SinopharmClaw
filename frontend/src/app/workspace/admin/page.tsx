"use client";

import { ArrowRight } from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";

import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { applicationLink } from "@/core/organization/admin-links";

const steps = [
  {
    label: "维护组织与账号",
    detail: "建立部门树，准备可用于验收的账号。",
    href: ADMIN_PAGES.organization,
  },
  {
    label: "创建应用和连接数据源",
    detail: "选择业务表，学习字段，核对指标口径后发布。",
    href: applicationLink("overview"),
  },
  {
    label: "配置业务角色和数据权限",
    detail: "为有权使用应用的账号分配角色及部门范围。",
    href: ADMIN_PAGES.roles,
  },
  {
    label: "发布业务技能",
    detail: "登记已发布指标，试跑并审核，发布到目标智能体。",
    href: ADMIN_PAGES.studio,
  },
  {
    label: "配置智能体和验证调度",
    detail: "核对智能体使用名单，用普通账号试问，通过后扩大使用范围。",
    href: ADMIN_PAGES.agents,
  },
];

export default function AdminPage() {
  const { user } = useAuth();
  if (user?.system_role === "regional_admin") redirect(ADMIN_PAGES.users);
  if (user?.system_role !== "admin") return null;
  return (
    <section className="space-y-5">
      <header>
        <h1 className="text-xl font-semibold">业务应用上线</h1>
        <p className="text-muted-foreground mt-1 text-sm">
          首次配置可按以下顺序操作。
        </p>
      </header>
      <ol className="grid max-w-3xl gap-2">
        {steps.map(({ label, detail, href }) => (
          <li key={href}>
            <Link
              href={href}
              className="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-lg border p-4"
            >
              <span>
                <span className="block text-sm font-medium">{label}</span>
                <span className="text-muted-foreground mt-1 block text-sm">
                  {detail}
                </span>
              </span>
              <ArrowRight size={16} aria-hidden />
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}
