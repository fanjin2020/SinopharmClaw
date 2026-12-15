"use client";

import {
  BotIcon,
  BellIcon,
  CableIcon,
  InfoIcon,
  BrainIcon,
  PaletteIcon,
  UsersRoundIcon,
  TimerIcon,
} from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useState } from "react";

import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { SettingsSection as SettingsPageSection } from "./settings-section";

function SettingsPageLoading() {
  return (
    <p role="status" className="text-muted-foreground py-8 text-center text-sm">
      Loading…
    </p>
  );
}

const RuntimePreferencesForm = dynamic(
  () =>
    import("./runtime-preferences").then(
      (module) => module.RuntimePreferencesForm,
    ),
  { loading: SettingsPageLoading },
);
const AppearanceSettingsPage = dynamic(
  () =>
    import("./appearance-settings-page").then(
      (module) => module.AppearanceSettingsPage,
    ),
  { loading: SettingsPageLoading },
);
const ChannelsSettingsPage = dynamic(
  () =>
    import("./channels-settings-page").then(
      (module) => module.ChannelsSettingsPage,
    ),
  { loading: SettingsPageLoading },
);
const MemorySettingsPage = dynamic(
  () =>
    import("./memory-settings-page").then(
      (module) => module.MemorySettingsPage,
    ),
  { loading: SettingsPageLoading },
);
const NotificationSettingsPage = dynamic(
  () =>
    import("./notification-settings-page").then(
      (module) => module.NotificationSettingsPage,
    ),
  { loading: SettingsPageLoading },
);
const SubagentSettingsPage = dynamic(
  () =>
    import("./subagent-settings-page").then(
      (module) => module.SubagentSettingsPage,
    ),
  { loading: SettingsPageLoading },
);
const ModelSettingsPage = dynamic(
  () =>
    import("./model-settings-page").then((module) => module.ModelSettingsPage),
  { loading: SettingsPageLoading },
);
const AboutSettingsPage = dynamic(
  () =>
    import("./about-settings-page").then((module) => module.AboutSettingsPage),
  { loading: SettingsPageLoading },
);

export type SettingsSection =
  | "models"
  | "runtime"
  | "appearance"
  | "channels"
  | "memory"
  | "subagents"
  | "notification"
  | "about";

type SettingsDialogProps = React.ComponentProps<typeof Dialog> & {
  defaultSection?: SettingsSection;
};

export function SettingsDialog(props: SettingsDialogProps) {
  const { defaultSection: requested = "appearance", ...dialogProps } = props;
  const { user } = useAuth();
  const privileged =
    user?.system_role === "admin" || user?.system_role === "regional_admin";
  const defaultSection =
    !privileged && (requested === "models" || requested === "runtime")
      ? "appearance"
      : requested;
  const { t } = useI18n();
  const [activeSection, setActiveSection] =
    useState<SettingsSection>(defaultSection);

  useEffect(() => {
    // 打开对话框时， 确保活动部分遵循调用方的意向。
    // 这样可以让像"About"这样的触发器直接打开该页面上的对话。
    if (dialogProps.open) {
      setActiveSection(defaultSection);
    }
  }, [defaultSection, dialogProps.open]);

  const sections: {
    id: SettingsSection;
    label: string;
    icon: typeof BotIcon;
  }[] = [
    { id: "models", label: t.settings.sections.models, icon: BotIcon },
    { id: "runtime", label: t.runtimePreferences.run.title, icon: TimerIcon },
    {
      id: "appearance",
      label: t.settings.sections.appearance,
      icon: PaletteIcon,
    },
    {
      id: "notification",
      label: t.settings.sections.notification,
      icon: BellIcon,
    },
    {
      id: "channels",
      label: t.settings.sections.channels,
      icon: CableIcon,
    },
    {
      id: "memory",
      label: t.settings.sections.memory,
      icon: BrainIcon,
    },
    {
      id: "subagents",
      label: t.settings.sections.subagents,
      icon: UsersRoundIcon,
    },
    { id: "about", label: t.settings.sections.about, icon: InfoIcon },
  ];
  return (
    <Dialog
      {...dialogProps}
      onOpenChange={(open) => props.onOpenChange?.(open)}
    >
      <DialogContent
        className="flex h-[75vh] max-h-[calc(100vh-2rem)] flex-col sm:max-w-5xl md:max-w-6xl"
        aria-describedby={undefined}
      >
        <DialogHeader className="gap-1">
          <DialogTitle>{t.settings.title}</DialogTitle>
          <p className="text-muted-foreground text-sm">
            {t.settings.description}
          </p>
        </DialogHeader>
        <div className="grid min-h-0 flex-1 gap-4 md:grid-cols-[220px_minmax(0,1fr)]">
          <nav className="bg-sidebar min-h-0 overflow-y-auto rounded-lg border p-2">
            <ul className="space-y-1 pr-1">
              {sections
                .filter(
                  (item) =>
                    privileged ||
                    (item.id !== "models" && item.id !== "runtime"),
                )
                .map(({ id, label, icon: Icon }) => {
                  const active = activeSection === id;
                  return (
                    <li key={id}>
                      <button
                        type="button"
                        onClick={() => setActiveSection(id)}
                        className={cn(
                          "flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
                          active
                            ? "bg-primary text-primary-foreground shadow-sm"
                            : "text-muted-foreground hover:bg-muted hover:text-foreground",
                        )}
                      >
                        <Icon className="size-4" />
                        <span>{label}</span>
                      </button>
                    </li>
                  );
                })}
            </ul>
          </nav>
          <ScrollArea className="h-full min-h-0 rounded-lg border">
            <div className="space-y-8 p-6">
              {privileged && activeSection === "models" && (
                <ModelSettingsPage />
              )}
              {privileged && activeSection === "runtime" && (
                <SettingsPageSection
                  title={t.runtimePreferences.run.title}
                  description={
                    user?.system_role === "admin"
                      ? "全局运行上限对所有网页账号生效。分级管理员可为自己设置更低的上限。"
                      : "仅调整本账号的单轮运行限制，不能超过系统管理员设定的上限。"
                  }
                >
                  <RuntimePreferencesForm section="run" />
                </SettingsPageSection>
              )}
              {activeSection === "appearance" && <AppearanceSettingsPage />}
              {activeSection === "memory" && <MemorySettingsPage />}
              {activeSection === "subagents" && <SubagentSettingsPage />}
              {activeSection === "notification" && <NotificationSettingsPage />}
              {activeSection === "channels" && <ChannelsSettingsPage />}
              {activeSection === "about" && <AboutSettingsPage />}
            </div>
          </ScrollArea>
        </div>
      </DialogContent>
    </Dialog>
  );
}
