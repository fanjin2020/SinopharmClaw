"use client";

import { Check, FolderInput, FolderMinus, Plus } from "lucide-react";
import { useCallback, useState } from "react";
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
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/core/i18n/hooks";
import { useCreateProject, useProjects } from "@/core/projects";
import { useMoveThreadToProject } from "@/core/threads/hooks";
import type { AgentThread } from "@/core/threads/types";
import { projectIdOfThread } from "@/core/threads/utils";
import { isIMEComposing } from "@/lib/ime";

/**
 * 将一个会话的下拉菜单的“ 移动到投影” 子菜单: 活动项
 * 目( 请检查当前项目上的标记), “ 新建项目...
 * ” (打开创建对话框), 当指定会话时“ 从项目中删除
 * ”。 归档的项目从未出现， 因为只询问“ 活动” 列表。
 *
 * 菜单内容 ONLY 菜单内容 DropdownMenuContent
 * 关闭时卸载了孩子，所以创建对话框生活在菜单之外:"新项目"项目代表
 * 到 `onNewProject`,呼叫者挂载 `NewProjectDialog`
 * 作为 DropdownMenu 的同名兄弟会(与
 * `ThreadSidebarItem` 中重命名对话框所用的模式相同).
 */
export function MoveToProjectMenu({
  thread,
  onNewProject,
  onMoveProject,
}: {
  thread: AgentThread;
  onNewProject: () => void;
  onMoveProject: (projectId: string | null) => void;
}) {
  const { t } = useI18n();
  const { data: projects } = useProjects("active");

  const currentProjectId = projectIdOfThread(thread);

  // 演示:移动突变活在持久性 `ThreadSidebarItem`
  // (这个子菜单在滴出后会卸载，
  // 因此这里拥有的突变会失去故障时的错误处理)上。
  const handleMove = useCallback(
    (projectId: string | null) => {
      if (projectId === currentProjectId) {
        return;
      }
      onMoveProject(projectId);
    },
    [currentProjectId, onMoveProject],
  );

  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger>
        <FolderInput className="text-muted-foreground" />
        <span>{t.projects.moveToProject}</span>
      </DropdownMenuSubTrigger>
      <DropdownMenuSubContent className="w-56">
        {projects?.map((project) => (
          <DropdownMenuItem
            key={project.id}
            onSelect={() => handleMove(project.id)}
          >
            {project.id === currentProjectId ? (
              <Check className="text-muted-foreground" />
            ) : (
              <span aria-hidden="true" className="size-4 shrink-0" />
            )}
            <span className="truncate">{project.name}</span>
          </DropdownMenuItem>
        ))}
        {projects && projects.length > 0 && <DropdownMenuSeparator />}
        <DropdownMenuItem onSelect={onNewProject}>
          <Plus className="text-muted-foreground" />
          <span>{t.projects.newProject}…</span>
        </DropdownMenuItem>
        {currentProjectId !== null && (
          <DropdownMenuItem onSelect={() => handleMove(null)}>
            <FolderMinus className="text-muted-foreground" />
            <span>{t.projects.removeFromProject}</span>
          </DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled>
          <span className="text-xs">{t.projects.moveToProjectHint}</span>
        </DropdownMenuItem>
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  );
}

/**
 * 移动到项目流的“ 新项目” 对话框。 必须挂载 OUTSIDE
 * 会话 DropdownMenuContent (作
 * 为 DropdownMenu 的兄弟姐妹), 这样它才能
 * 在菜单关闭后幸存下来。 在成功创建时， 会话被移入新项目。
 */
export function NewProjectDialog({
  thread,
  open,
  onOpenChange,
}: {
  thread: AgentThread;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const { mutate: createProject, isPending: isCreating } = useCreateProject();
  const { mutate: moveThreadToProject } = useMoveThreadToProject();

  const [createName, setCreateName] = useState("");

  const handleOpenChange = useCallback(
    (nextOpen: boolean) => {
      if (!nextOpen) {
        setCreateName("");
      }
      onOpenChange(nextOpen);
    },
    [onOpenChange],
  );

  const handleCreateSubmit = useCallback(() => {
    const name = createName.trim();
    if (!name || isCreating) {
      return;
    }
    createProject(
      { name },
      {
        onSuccess: (project) => {
          handleOpenChange(false);
          moveThreadToProject(
            { threadId: thread.thread_id, projectId: project.id },
            {
              onError: (error) => {
                toast.error(
                  error instanceof Error && error.message
                    ? error.message
                    : t.projects.moveFailed,
                );
              },
            },
          );
        },
        onError: (error) => {
          toast.error(
            error instanceof Error && error.message
              ? error.message
              : t.projects.createFailed,
          );
        },
      },
    );
  }, [
    createProject,
    createName,
    isCreating,
    handleOpenChange,
    moveThreadToProject,
    t.projects.createFailed,
    t.projects.moveFailed,
    thread.thread_id,
  ]);

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-[425px]">
        <DialogHeader>
          <DialogTitle>{t.projects.newProject}</DialogTitle>
        </DialogHeader>
        <div className="py-4">
          <Input
            value={createName}
            onChange={(e) => setCreateName(e.target.value)}
            placeholder={t.projects.namePlaceholder}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !isIMEComposing(e)) {
                e.preventDefault();
                handleCreateSubmit();
              }
            }}
          />
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)}>
            {t.common.cancel}
          </Button>
          <Button
            onClick={handleCreateSubmit}
            disabled={!createName.trim() || isCreating}
          >
            {t.projects.create}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
