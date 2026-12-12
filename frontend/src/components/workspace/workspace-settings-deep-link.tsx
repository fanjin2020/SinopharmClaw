"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef } from "react";

import {
  ADMIN_PAGES,
  WORKSPACE_ACCOUNT,
} from "@/core/auth/workspace-administration";

import {
  openSettingsDialog,
  setSettingsDialogOpen,
  type SettingsSection,
  useSettingsDialog,
} from "./settings";

// 记录表:编译器执行每 SettingsSection 一条目，因此
// 新一节不能默默地从 `?settings=` 深链接中保持无法到达。
const SETTINGS_SECTIONS: Record<SettingsSection, true> = {
  models: true,
  runtime: true,
  appearance: true,
  channels: true,
  memory: true,
  subagents: true,
  notification: true,
  about: true,
};

function asSettingsSection(value: string | null): SettingsSection | null {
  if (!value) return null;
  // `=== true` 拒绝继承的密钥(" toString "在
  // obj中是 true ),而" `in` "和"赤裸"索引都承认。
  return SETTINGS_SECTIONS[value as SettingsSection] === true
    ? (value as SettingsSection)
    : null;
}

/**
 * 将 `?settings=<section>` 查询参数连接到共享
 * 设置对话框。 它不会挂载自己的对话框 — 单个的QQlink
 * SettingsDialogHost } 使一个对话框成为 – 因此
 * 深层链接永远不能与从导航菜单或命令调色板打开的第二个对话框相竞争。
 */
export function WorkspaceSettingsDeepLink() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { open } = useSettingsDialog();
  const openedFromDeepLinkRef = useRef(false);

  useEffect(() => {
    const requested = searchParams.get("settings");
    if (requested === "account" || requested === "users") {
      openedFromDeepLinkRef.current = false;
      setSettingsDialogOpen(false);
      router.replace(
        requested === "account" ? WORKSPACE_ACCOUNT : ADMIN_PAGES.users,
      );
      return;
    }
    const nextSection = asSettingsSection(requested);
    if (nextSection) {
      openedFromDeepLinkRef.current = true;
      openSettingsDialog(nextSection);
    }
  }, [router, searchParams]);

  useEffect(() => {
    if (open || !openedFromDeepLinkRef.current) {
      return;
    }
    openedFromDeepLinkRef.current = false;
    if (searchParams.has("settings")) {
      const next = new URLSearchParams(searchParams);
      next.delete("settings");
      const suffix = next.toString();
      router.replace(suffix ? `${pathname}?${suffix}` : pathname, {
        scroll: false,
      });
    }
  }, [open, pathname, router, searchParams]);

  return null;
}
