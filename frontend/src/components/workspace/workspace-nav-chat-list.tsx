"use client";

import {
  BotIcon,
  BookOpen,
  CalendarClock,
  MessagesSquare,
  BlocksIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  SidebarGroup,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useAgentsApiEnabled } from "@/core/agents";
import { useAuth } from "@/core/auth/AuthProvider";
import { HANDBOOK_PATH, canReadHandbook } from "@/core/handbook/catalog";
import { useI18n } from "@/core/i18n/hooks";

export function WorkspaceNavChatList() {
  const { t } = useI18n();
  const pathname = usePathname();
  const { user } = useAuth();
  const { enabled: agentsEnabled } = useAgentsApiEnabled();
  return (
    <SidebarGroup className="pt-1">
      <SidebarMenu>
        <SidebarMenuItem>
          <SidebarMenuButton isActive={pathname === "/workspace/chats"} asChild>
            <Link className="text-muted-foreground" href="/workspace/chats">
              <MessagesSquare />
              <span>{t.sidebar.chats}</span>
            </Link>
          </SidebarMenuButton>
        </SidebarMenuItem>
        <SidebarMenuItem>
          {agentsEnabled ? (
            <SidebarMenuButton
              isActive={pathname.startsWith("/workspace/agents")}
              asChild
            >
              <Link className="text-muted-foreground" href="/workspace/agents">
                <BotIcon />
                <span>{t.sidebar.agents}</span>
              </Link>
            </SidebarMenuButton>
          ) : (
            // 已禁用: aria- disabled 驱动侧边栏 CVA
            // 压制按钮上指针事件， 所以把它包裹在一个可悬浮的间距中， 仍
            // 会显示鼠标用户的“ 特性未启用 ” 工具提示。 按钮会按制表顺
            // 序( 编号 tabIndex QQ-1}), 并且通过
            // aria- descriptby 被线接通到一个可视隐藏的原因。
            // 键盘和屏幕阅读器用户也了解它为什么被禁用。
            <Tooltip>
              <TooltipTrigger asChild>
                {/* 光标未分配的值在跨度(仍然接收指
                    针事件的要素),而不是惰性按钮。 */}
                <span className="block w-full cursor-not-allowed">
                  <SidebarMenuButton
                    className="text-muted-foreground/50"
                    aria-disabled
                    aria-describedby="agents-disabled-reason"
                  >
                    <BotIcon />
                    <span>{t.sidebar.agents}</span>
                  </SidebarMenuButton>
                  <span id="agents-disabled-reason" className="sr-only">
                    {t.sidebar.agentsDisabledTooltip}
                  </span>
                </span>
              </TooltipTrigger>
              <TooltipContent side="right">
                {t.sidebar.agentsDisabledTooltip}
              </TooltipContent>
            </Tooltip>
          )}
        </SidebarMenuItem>
        <SidebarMenuItem>
          <SidebarMenuButton
            isActive={pathname.startsWith("/workspace/scheduled-tasks")}
            asChild
          >
            <Link
              className="text-muted-foreground"
              href="/workspace/scheduled-tasks"
            >
              <CalendarClock />
              <span>{t.sidebar.scheduledTasks}</span>
            </Link>
          </SidebarMenuButton>
        </SidebarMenuItem>
        <SidebarMenuItem>
          <SidebarMenuButton
            isActive={pathname.startsWith("/workspace/capabilities")}
            asChild
          >
            <Link
              className="text-muted-foreground"
              href="/workspace/capabilities"
            >
              <BlocksIcon />
              <span>{t.capabilities.title}</span>
            </Link>
          </SidebarMenuButton>
        </SidebarMenuItem>
        {canReadHandbook(user) && (
          <SidebarMenuItem>
            <SidebarMenuButton
              isActive={
                pathname === HANDBOOK_PATH ||
                pathname.startsWith(`${HANDBOOK_PATH}/`)
              }
              asChild
            >
              <a
                className="text-muted-foreground"
                href={HANDBOOK_PATH}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={t.sidebar.handbook}
              >
                <BookOpen />
                <span>{t.sidebar.handbook}</span>
              </a>
            </SidebarMenuButton>
          </SidebarMenuItem>
        )}
      </SidebarMenu>
    </SidebarGroup>
  );
}
