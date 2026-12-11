"use client";

import dynamic from "next/dynamic";

import {
  setSettingsDialogOpen,
  useSettingsDialog,
} from "./settings-dialog-store";

const SettingsDialog = dynamic(
  () => import("./settings-dialog").then((module) => module.SettingsDialog),
  {
    ssr: false,
    loading: () => (
      <div className="bg-background/80 fixed inset-0 z-50 grid place-items-center backdrop-blur-sm">
        <p role="status" className="text-muted-foreground text-sm">
          Loading settings…
        </p>
      </div>
    ),
  },
);

/**
 * 单一的全应用程序设置对话框实例。
 *
 * 在工作空间根上挂一次。每个入站点(
 * 导航菜单，命令调色板，深链接)通过共
 * 享商店打开，而不是自挂自有对话框。
 */
export function SettingsDialogHost() {
  const { open, section } = useSettingsDialog();
  if (!open) return null;
  return (
    <SettingsDialog
      open={open}
      onOpenChange={setSettingsDialogOpen}
      defaultSection={section}
    />
  );
}
