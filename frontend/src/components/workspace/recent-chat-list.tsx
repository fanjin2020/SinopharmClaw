"use client";

import {
  Archive,
  Download,
  FileJson,
  FileText,
  MoreHorizontal,
  Pencil,
  Pin,
  PinOff,
  Share2,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { ConversationExtensionActions } from "@/components/workspace/conversation-extension-actions";
import { getAPIClient } from "@/core/api";
import { useAuth } from "@/core/auth/AuthProvider";
import { hasPermission, PERMISSIONS } from "@/core/auth/permissions";
import { writeTextToClipboard } from "@/core/clipboard";
import { useI18n } from "@/core/i18n/hooks";
import { useProjects } from "@/core/projects";
import { useLocalSettings } from "@/core/settings";
import { isStaticWebsiteOnly } from "@/core/static-mode";
import { exportThread, type ThreadExportFormat } from "@/core/threads/export";
import {
  fetchThreadExportMessages,
  useInfiniteThreads,
  useMoveThreadToProject,
  usePinThread,
  useRenameThread,
} from "@/core/threads/hooks";
import { threadOriginOf } from "@/core/threads/origin";
import {
  flattenThreadBranches,
  type ThreadBranchEntry,
} from "@/core/threads/thread-branch-tree";
import { buildThreadListModel } from "@/core/threads/thread-list-model";
import type { AgentThread, AgentThreadState } from "@/core/threads/types";
import {
  channelSourceOfThread,
  isThreadPinned,
  pathOfThread,
  projectIdOfThread,
  titleOfThread,
} from "@/core/threads/utils";
import { env } from "@/env";
import { isIMEComposing } from "@/lib/ime";

import { MoveToProjectMenu, NewProjectDialog } from "./move-to-project-menu";
import {
  ThreadOriginIcon,
  ThreadUnreadDot,
  unreadLabelOfThread,
} from "./thread-channel-source";
import { useThreadDeleteDialog } from "./thread-delete-dialog";
import { VirtualThreadList } from "./thread-list-virtualizer";
import { useThreadArchiveAction } from "./use-thread-archive-action";

/**
 * 侧边栏中单行会话:链接+悬浮动作菜单(pin, rename,
 * share, export, ext)+重命名对话框。 由平直的最近聊
 * 天列表和组合逐个项目渲染共享于 `ProjectsSection`.
 */
export function ThreadSidebarItem({
  thread,
  isActive,
  branchEntry,
  recentThreadId,
}: {
  thread: AgentThread;
  isActive: boolean;
  branchEntry?: ThreadBranchEntry | undefined;
  recentThreadId?: string | undefined;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const canDeleteThreads = hasPermission(user, PERMISSIONS.THREADS_DELETE);
  const requestDelete = useThreadDeleteDialog();
  const { mutate: renameThread } = useRenameThread();
  const { mutate: updatePinnedThread } = usePinThread();
  // 移动突变是这里拥有的(而不是内部 `MoveToProjectMenu`
  // ),因为选择一个工程会关闭下拉并卸
  // 载菜单——在失败的请求解决之前会丢弃在那里注册的平移
  // `onError`。这行会一直存在，所以钩位 `onError`
  // 总是会起火。与该类相同的所有权-自控先例是:
  // `NewProjectDialog` 号文如下。
  const { mutate: moveThreadToProject } = useMoveThreadToProject({
    onError: (error) => {
      toast.error(
        error instanceof Error && error.message
          ? error.message
          : t.projects.moveFailed,
      );
    },
  });

  const handleMoveProject = useCallback(
    (projectId: string | null) => {
      moveThreadToProject({ threadId: thread.thread_id, projectId });
    },
    [moveThreadToProject, thread.thread_id],
  );
  const archiveAction = useThreadArchiveAction();

  const [renameDialogOpen, setRenameDialogOpen] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [newProjectDialogOpen, setNewProjectDialogOpen] = useState(false);
  const [exporting, setExporting] = useState(false);

  const handleRenameSubmit = useCallback(() => {
    if (renameValue.trim()) {
      renameThread(
        { threadId: thread.thread_id, title: renameValue.trim() },
        {
          onSuccess: () => {
            setRenameDialogOpen(false);
            setRenameValue("");
          },
          onError: (error) => {
            toast.error(
              error instanceof Error && error.message
                ? error.message
                : t.common.renameFailed,
            );
          },
        },
      );
    }
  }, [renameThread, thread.thread_id, renameValue, t.common.renameFailed]);

  const handleTogglePin = useCallback(() => {
    updatePinnedThread(
      {
        threadId: thread.thread_id,
        pinned: !isThreadPinned(thread),
      },
      {
        onError: (err) => {
          toast.error(
            err instanceof Error ? err.message : t.chats.pinChatFailed,
          );
        },
      },
    );
  }, [t.chats.pinChatFailed, thread, updatePinnedThread]);

  const handleShare = useCallback(async () => {
    // 总是使用Vercel URL 进行共享，以便其他人可以访问
    const VERCEL_URL = "https://deer-flow-v2.vercel.app";
    const isLocalhost =
      window.location.hostname === "localhost" ||
      window.location.hostname === "127.0.0.1";
    // 于 localhost:使用Vercel URL; 在生产:使用当前来源
    const baseUrl = isLocalhost ? VERCEL_URL : window.location.origin;
    const shareUrl = `${baseUrl}${pathOfThread(thread)}`;
    try {
      const didCopy = await writeTextToClipboard(shareUrl);
      if (!didCopy) {
        toast.error(t.clipboard.failedToCopyToClipboard);
        return;
      }

      toast.success(t.clipboard.linkCopied);
    } catch {
      toast.error(t.clipboard.failedToCopyToClipboard);
    }
  }, [t, thread]);

  const handleExport = useCallback(
    async (format: ThreadExportFormat) => {
      setExporting(true);
      try {
        const messages = isStaticWebsiteOnly()
          ? ((
              await getAPIClient().threads.getState<AgentThreadState>(
                thread.thread_id,
              )
            ).values?.messages ?? [])
          : await fetchThreadExportMessages(thread.thread_id);
        if (messages.length === 0) {
          toast.error(t.conversation.noMessages);
          return;
        }
        exportThread(thread, messages, format);
        toast.success(t.common.exportSuccess);
      } catch (error) {
        console.error(error);
        toast.error(t.common.exportFailed);
      } finally {
        setExporting(false);
      }
    },
    [t, thread],
  );

  const channelSource = channelSourceOfThread(thread, t);
  const origin = threadOriginOf(thread);
  const pinned = isThreadPinned(thread);
  const parentTitle = branchEntry?.parentThread
    ? titleOfThread(branchEntry.parentThread, t.pages.untitled)
    : null;
  const title = titleOfThread(thread, t.pages.untitled);
  const branchLabel = parentTitle
    ? t.chats.branchLabel(title, parentTitle)
    : undefined;
  // 打开的会话正在被读取，因此它从未显示出
  // 点(聊天页清除了它的服务器侧未读状态).
  const unread = thread.unread === true && !isActive;
  const rowLabel = unread
    ? unreadLabelOfThread(branchLabel ?? title, t, origin)
    : branchLabel;

  return (
    <SidebarMenuItem className="group/side-menu-item">
      <SidebarMenuButton isActive={isActive} asChild>
        <Link
          aria-label={rowLabel}
          className="text-muted-foreground min-w-0 whitespace-nowrap group-hover/side-menu-item:overflow-hidden"
          data-unread={unread ? "true" : undefined}
          data-branch-depth={
            branchEntry && branchEntry.depth > 0 ? branchEntry.depth : undefined
          }
          data-branch-parent-id={branchEntry?.parentThread?.thread_id}
          href={pathOfThread(thread)}
          title={branchLabel}
        >
          {branchEntry && branchEntry.depth > 0 && (
            <span
              aria-hidden="true"
              className="text-muted-foreground/70 shrink-0 font-mono text-[10px] leading-none"
              data-testid="thread-branch-stem"
              style={{
                marginLeft: `${Math.min(branchEntry.depth - 1, 1) * 8}px`,
              }}
            >
              {branchEntry.isLastSibling ? "└─" : "├─"}
            </span>
          )}
          <ThreadOriginIcon origin={origin} />
          {pinned && (
            <Pin
              aria-hidden="true"
              className="text-muted-foreground size-3.5 shrink-0"
            />
          )}
          <span className="min-w-0 truncate">{title}</span>
          {(channelSource !== null || unread) && (
            <span className="ml-auto inline-flex shrink-0 items-center gap-1.5">
              {channelSource && (
                <span
                  className="bg-muted text-muted-foreground inline-flex h-5 max-w-14 shrink-0 items-center rounded-md px-1.5 text-[10px] font-medium"
                  title={t.threads.origin.fromProvider(channelSource.label)}
                >
                  <span className="truncate">{channelSource.label}</span>
                </span>
              )}
              {unread && <ThreadUnreadDot />}
            </span>
          )}
        </Link>
      </SidebarMenuButton>
      {env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <SidebarMenuAction
              showOnHover
              className="bg-background/50 hover:bg-background after:left-0!"
            >
              <MoreHorizontal />
              <span className="sr-only">{t.common.more}</span>
            </SidebarMenuAction>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            className="w-48 rounded-lg"
            side={"right"}
            align={"start"}
          >
            <ConversationExtensionActions
              context={{ thread }}
              placement="menu"
            />
            <DropdownMenuItem onSelect={handleTogglePin}>
              {pinned ? (
                <PinOff className="text-muted-foreground" />
              ) : (
                <Pin className="text-muted-foreground" />
              )}
              <span>{pinned ? t.chats.unpinChat : t.chats.pinChat}</span>
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => {
                setRenameValue(titleOfThread(thread, t.pages.untitled));
                setRenameDialogOpen(true);
              }}
            >
              <Pencil className="text-muted-foreground" />
              <span>{t.common.rename}</span>
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void handleShare()}>
              <Share2 className="text-muted-foreground" />
              <span>{t.common.share}</span>
            </DropdownMenuItem>
            <DropdownMenuSub>
              <DropdownMenuSubTrigger disabled={exporting}>
                <Download className="text-muted-foreground" />
                <span>{t.common.export}</span>
              </DropdownMenuSubTrigger>
              <DropdownMenuSubContent>
                <DropdownMenuItem
                  onSelect={() => void handleExport("markdown")}
                >
                  <FileText className="text-muted-foreground" />
                  <span>{t.common.exportAsMarkdown}</span>
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => void handleExport("json")}>
                  <FileJson className="text-muted-foreground" />
                  <span>{t.common.exportAsJSON}</span>
                </DropdownMenuItem>
              </DropdownMenuSubContent>
            </DropdownMenuSub>
            <DropdownMenuItem
              disabled={archiveAction.isPending}
              onSelect={() => archiveAction.setArchived(thread.thread_id, true)}
            >
              <Archive className="text-muted-foreground" />
              <span>{t.chats.archiveChat}</span>
            </DropdownMenuItem>
            <MoveToProjectMenu
              thread={thread}
              onNewProject={() => setNewProjectDialogOpen(true)}
              onMoveProject={handleMoveProject}
            />
            {canDeleteThreads && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  onSelect={() => requestDelete({ thread, recentThreadId })}
                >
                  <Trash2 className="text-muted-foreground" />
                  <span>{t.common.delete}</span>
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      )}

      {/* 重命名对话框 */}
      <Dialog open={renameDialogOpen} onOpenChange={setRenameDialogOpen}>
        <DialogContent className="sm:max-w-[425px]">
          <DialogHeader>
            <DialogTitle>{t.common.rename}</DialogTitle>
          </DialogHeader>
          <div className="py-4">
            <Input
              value={renameValue}
              onChange={(e) => setRenameValue(e.target.value)}
              placeholder={t.common.rename}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !isIMEComposing(e)) {
                  e.preventDefault();
                  handleRenameSubmit();
                }
              }}
            />
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setRenameDialogOpen(false)}
            >
              {t.common.cancel}
            </Button>
            <Button onClick={handleRenameSubmit}>{t.common.save}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {/* 新建工程对话框( 挂在 DropdownMenu 外，
          因此它能在“ 新建工程... ” 选中时关闭菜单中幸存) */}
      <NewProjectDialog
        thread={thread}
        open={newProjectDialogOpen}
        onOpenChange={setNewProjectDialogOpen}
      />
    </SidebarMenuItem>
  );
}

export function RecentChatList() {
  const { t } = useI18n();
  const pathname = usePathname();
  const { thread_id: threadIdFromPath } = useParams<{
    thread_id: string;
    agent_name?: string;
  }>();
  const [settings] = useLocalSettings();
  const groupByProject = settings.projectsDisplayMode === "grouped";
  // 静态- demo 模式从来不使项目组(
  // NameProjectsSection,因此,“分组”的偏
  // 好必须表现为平平，否则就指定了会话就会从名单中消失
  const grouped = groupByProject && !isStaticWebsiteOnly();
  const {
    data: infiniteThreads,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
  } = useInfiniteThreads({
    archived:
      env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true" ? undefined : false,
  });
  // 项目发现是集合模式的排除预言的双倍:当项目组实际能提供
  // `ProjectsSection` 时，指定会话的项目可能留下这个平
  // 面列表 ONLY。 任何查询错误(或未载入的数据)的得分
  // `null` – 排除任何东西(无法看见),以及会话项目编号对两
  // 个列表都不清楚的 TanStack dedupes也留在此处。
  // 与 `GroupedProjectList` 共享查询。
  // 发现查询只提供分组模式过滤器。在默认平面模式下，结果
  // 无人读取，因此，在分组模式启动时，将两个工程的回转
  // `GroupedProjectList` 从页面负载中
  // 取出这些相同的密钥，并 TanStack 去掉观察者。
  const activeProjectsQuery = useProjects("active", { enabled: grouped });
  const archivedProjectsQuery = useProjects("archived", { enabled: grouped });
  const knownProjectIds = useMemo(() => {
    const activeProjects = activeProjectsQuery.data;
    const archivedProjects = archivedProjectsQuery.data;
    if (
      activeProjectsQuery.isError ||
      archivedProjectsQuery.isError ||
      !activeProjects ||
      !archivedProjects
    ) {
      return null;
    }
    return new Set(
      [...activeProjects, ...archivedProjects].map((project) => project.id),
    );
  }, [
    activeProjectsQuery.data,
    activeProjectsQuery.isError,
    archivedProjectsQuery.data,
    archivedProjectsQuery.isError,
  ]);
  const threadListModel = useMemo(
    () => buildThreadListModel(infiniteThreads?.pages ?? []),
    [infiniteThreads?.pages],
  );
  const { threads } = threadListModel;
  const displayedThreads = useMemo(() => {
    if (
      !threadIdFromPath ||
      threadListModel.displayedThreads.some(
        (thread) => thread.thread_id === threadIdFromPath,
      )
    ) {
      return threadListModel.displayedThreads;
    }
    const activeThread = threadListModel.byId.get(threadIdFromPath);
    return activeThread
      ? [...threadListModel.displayedThreads, activeThread]
      : threadListModel.displayedThreads;
  }, [threadIdFromPath, threadListModel]);
  // 在分组模式下，项目指定会话在其项目标题下
  // `ProjectsSection` 渲染。此列表仅保留未指定
  // 会话——加上任何项目不能使一组(未知的id,或项目发
  // 现失败/装入)的被指定会话，所以没有聊天无声地消失。
  const visibleThreads = useMemo(
    () =>
      grouped && knownProjectIds
        ? displayedThreads.filter((thread) => {
            const projectId = projectIdOfThread(thread);
            return projectId === null || !knownProjectIds.has(projectId);
          })
        : displayedThreads,
    [grouped, displayedThreads, knownProjectIds],
  );
  const branchList = useMemo(() => {
    const entries = flattenThreadBranches(visibleThreads);
    return {
      entriesById: new Map(
        entries.map((entry) => [entry.thread.thread_id, entry]),
      ),
      threads: entries.map((entry) => entry.thread),
    };
  }, [visibleThreads]);

  const sentinelRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const element = sentinelRef.current;
    if (!element || !hasNextPage || !threadListModel.canLoadMore) {
      return;
    }
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting && hasNextPage && !isFetchingNextPage) {
          void fetchNextPage();
        }
      },
      { rootMargin: "120px 0px 120px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
    threadListModel.canLoadMore,
  ]);

  // 组合模式移动项目会话在 `ProjectsSection`
  // 下， 因此此列表可以是空的， 而服务器上仍然存在更旧的页面
  // (可能持有未指定会话)。 保留 pagination 控件，
  // 然后挂载。 平面模式保留原始的"空列表使无所事事" 行为。
  if (
    visibleThreads.length === 0 &&
    !(grouped && hasNextPage && threadListModel.canLoadMore)
  ) {
    return null;
  }
  return (
    <SidebarGroup>
      <SidebarGroupLabel>
        {env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true"
          ? t.sidebar.recentChats
          : t.sidebar.demoChats}
      </SidebarGroupLabel>
      <SidebarGroupContent className="group-data-[collapsible=icon]:pointer-events-none group-data-[collapsible=icon]:-mt-8 group-data-[collapsible=icon]:opacity-0">
        <SidebarMenu>
          {/* 当此切换到虚拟行时， 将页化保留在旧列表边界上。 */}
          <div
            className="flex w-full flex-col gap-1"
            style={{ overflowAnchor: "none" }}
          >
            <VirtualThreadList
              estimateSize={36}
              gap={4}
              items={branchList.threads}
              scrollParentSelector='[data-sidebar="content"]'
              renderItem={(thread) => (
                <ThreadSidebarItem
                  key={thread.thread_id}
                  thread={thread}
                  isActive={pathOfThread(thread) === pathname}
                  branchEntry={branchList.entriesById.get(thread.thread_id)}
                  recentThreadId={threads[0]?.thread_id}
                />
              )}
            />
            {hasNextPage && threadListModel.canLoadMore && (
              <>
                <Button
                  variant="ghost"
                  size="sm"
                  className="mx-2 my-1 w-[calc(100%-1rem)] justify-center text-xs"
                  onClick={() => void fetchNextPage()}
                  disabled={isFetchingNextPage}
                  data-testid="recent-chat-list-load-more"
                >
                  {isFetchingNextPage
                    ? t.chats.loadingMore
                    : t.chats.loadOlderChats}
                </Button>
                <div
                  ref={sentinelRef}
                  aria-hidden="true"
                  className="h-px w-full"
                  data-testid="recent-chat-list-sentinel"
                />
              </>
            )}
          </div>
        </SidebarMenu>
      </SidebarGroupContent>
    </SidebarGroup>
  );
}
