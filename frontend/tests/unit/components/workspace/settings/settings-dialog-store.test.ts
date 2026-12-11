import { afterEach, expect, test } from "@rstest/core";

import {
  getSettingsDialogSnapshot,
  openSettingsDialog,
  setSettingsDialogOpen,
  subscribeSettingsDialog,
} from "@/components/workspace/settings/settings-dialog-store";

afterEach(() => {
  // 测试之间重置共享模块状态。
  setSettingsDialogOpen(false);
});

test("starts closed on the default section", () => {
  expect(getSettingsDialogSnapshot()).toEqual({
    open: false,
    section: "appearance",
  });
});

test("openSettingsDialog opens on the requested section", () => {
  openSettingsDialog("notification");
  expect(getSettingsDialogSnapshot()).toEqual({
    open: true,
    section: "notification",
  });
});

test("setSettingsDialogOpen(false) keeps the last section", () => {
  openSettingsDialog("channels");
  setSettingsDialogOpen(false);
  expect(getSettingsDialogSnapshot()).toEqual({
    open: false,
    section: "channels",
  });
});

test("notifies subscribers only on real state changes", () => {
  let notifications = 0;
  const unsubscribe = subscribeSettingsDialog(() => {
    notifications += 1;
  });

  openSettingsDialog("notification");
  // 在同一节再次开放是无保留的，不得重新通知。
  openSettingsDialog("notification");
  expect(notifications).toBe(1);

  openSettingsDialog("memory");
  expect(notifications).toBe(2);

  unsubscribe();
  openSettingsDialog("about");
  // 取消订阅后不再通知。
  expect(notifications).toBe(2);
});
