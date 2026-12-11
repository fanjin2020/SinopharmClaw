"use client";

import { useCallback, useSyncExternalStore } from "react";

import type { SettingsSection } from "./settings-dialog";

type Listener = () => void;

type SettingsDialogState = {
  open: boolean;
  section: SettingsSection;
};

const listeners = new Set<Listener>();

let state: SettingsDialogState = { open: false, section: "appearance" };

function emitChange() {
  for (const listener of listeners) {
    listener();
  }
}

function setState(next: SettingsDialogState) {
  if (next.open === state.open && next.section === state.section) {
    return;
  }
  state = next;
  emitChange();
}

export function subscribeSettingsDialog(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getSettingsDialogSnapshot(): SettingsDialogState {
  return state;
}

const SERVER_SNAPSHOT: SettingsDialogState = {
  open: false,
  section: "appearance",
};

function getServerSnapshot(): SettingsDialogState {
  return SERVER_SNAPSHOT;
}

export function openSettingsDialog(section: SettingsSection) {
  setState({ open: true, section });
}

export function setSettingsDialogOpen(open: boolean) {
  setState({ open, section: state.section });
}

/**
 * 共享用于单一应用程序全局设置对话框的打开/ 分区状态。
 *
 * 多入门点(导航菜单，命令调色板， `?settings=` 深链
 * 接)驱动这家店而不是每个上架自己的 `SettingsDialog`,
 * 因此两个对话框永远无法随每进门的赛跑流量 e.g 同时打开。
 * 复制 Lark 认证设备码民调).
 */
export function useSettingsDialog() {
  const snapshot = useSyncExternalStore(
    subscribeSettingsDialog,
    getSettingsDialogSnapshot,
    getServerSnapshot,
  );

  const open = useCallback((section: SettingsSection) => {
    openSettingsDialog(section);
  }, []);

  const setOpen = useCallback((next: boolean) => {
    setSettingsDialogOpen(next);
  }, []);

  return {
    open: snapshot.open,
    section: snapshot.section,
    openSettings: open,
    setSettingsOpen: setOpen,
  };
}
