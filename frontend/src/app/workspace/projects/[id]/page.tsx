"use client";

import {
  Archive,
  Folder,
  MessageSquarePlus,
  RotateCcw,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Empty,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { ProjectDocumentsSection } from "@/components/workspace/projects/project-documents-section";
import { ProjectThreadsSection } from "@/components/workspace/projects/project-threads-section";
import {
  WorkspaceBody,
  WorkspaceContainer,
  WorkspaceHeader,
} from "@/components/workspace/workspace-container";
import { useI18n } from "@/core/i18n/hooks";
import {
  PROJECTS_CONFIG_DEFAULT,
  useArchiveProject,
  useDeleteProject,
  useInfiniteProjectThreads,
  usePatchProject,
  useProject,
  useProjectsConfig,
  useRestoreProject,
  type Project,
} from "@/core/projects";
import { isStaticWebsiteOnly } from "@/core/static-mode";
import { isIMEComposing } from "@/lib/ime";
import { cn } from "@/lib/utils";

function utf8ByteLength(value: string): number {
  return new TextEncoder().encode(value).length;
}

function newProjectChatPath(projectId: string): string {
  return `/workspace/chats/new?project=${encodeURIComponent(projectId)}`;
}

export default function ProjectPage() {
  const { t } = useI18n();
  const { id: projectId } = useParams<{ id: string }>();
  const projectQuery = useProject(projectId);
  const project = projectQuery.data;
  // 完全跳过会话项目404s——终点本身404s
  // 为一个缺失的项目，所以发射会是纯噪音。
  const threadsQuery = useInfiniteProjectThreads(projectId, {
    enabled: project != null,
  });
  const projectThreads = threadsQuery.data?.pages.flatMap((page) => page) ?? [];
  const [tab, setTab] = useState("chats");

  useEffect(() => {
    document.title = project?.name
      ? `${project.name} - ${t.pages.appName}`
      : `${t.projects.title} - ${t.pages.appName}`;
  }, [project?.name, t.projects.title, t.pages.appName]);

  // 静态演示模式有没有网关，并隐藏了每个工程表面。
  if (isStaticWebsiteOnly()) {
    return null;
  }

  return (
    <WorkspaceContainer>
      <WorkspaceHeader />
      <WorkspaceBody>
        <ScrollArea className="size-full">
          <div className="mx-auto flex w-full max-w-(--container-width-md) flex-col gap-8 p-6 pt-8">
            {projectQuery.isError ? (
              <ProjectNotFoundState />
            ) : project == null ? (
              <div className="text-muted-foreground py-16 text-center text-sm">
                {t.common.loading}
              </div>
            ) : (
              <>
                <ProjectHeader project={project} />
                <Tabs
                  value={tab}
                  onValueChange={setTab}
                  className="flex flex-col gap-6"
                >
                  <TabsList aria-label={project.name}>
                    <TabsTrigger value="chats">
                      {t.projects.threads}
                    </TabsTrigger>
                    <TabsTrigger value="documents">
                      {t.projects.documents}
                    </TabsTrigger>
                    <TabsTrigger value="instructions">
                      {t.projects.instructions}
                    </TabsTrigger>
                    <TabsTrigger value="settings">
                      {t.projects.settings}
                    </TabsTrigger>
                  </TabsList>
                  <TabsContent value="chats">
                    <ProjectThreadsSection query={threadsQuery} />
                  </TabsContent>
                  <TabsContent value="documents">
                    <ProjectDocumentsSection
                      project={project}
                      threads={projectThreads}
                    />
                  </TabsContent>
                  <TabsContent value="instructions">
                    {/* 工程id上的密钥:一个路由开关必须
                        重置编辑器，但保存回转 NOT 必
                        须重挂它——本节将服务器更新与所
                        输入的最后一个键值相协调，这样在保
                        存在飞行中幸存回转时键键键被键入。 */}
                    <ProjectInstructionsSection
                      key={project.id}
                      project={project}
                    />
                  </TabsContent>
                  <TabsContent value="settings">
                    {/* 仅标为工程id上的密钥，与指令标
                        签相同的合同:重命名保存回程
                        NOT 必须重挂该段——它调和服务器
                        的更新与最后一个键盘名称，这样键
                        盘键键键在保存在飞行中幸存回程。 */}
                    <ProjectSettingsSection
                      key={project.id}
                      project={project}
                    />
                  </TabsContent>
                </Tabs>
              </>
            )}
          </div>
        </ScrollArea>
      </WorkspaceBody>
    </WorkspaceContainer>
  );
}

function ProjectNotFoundState() {
  const { t } = useI18n();
  return (
    <Empty className="py-16">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <Folder />
        </EmptyMedia>
        <EmptyTitle>{t.projects.notFound}</EmptyTitle>
      </EmptyHeader>
    </Empty>
  );
}

function ProjectHeader({ project }: { project: Project }) {
  const { t } = useI18n();
  return (
    <header className="flex flex-wrap items-center gap-3">
      <h1 className="min-w-0 flex-1 truncate text-2xl font-semibold">
        {project.name}
      </h1>
      {project.status === "archived" && (
        <Badge variant="secondary">{t.projects.archived}</Badge>
      )}
      {project.status !== "archived" && (
        <Button asChild>
          <Link href={newProjectChatPath(project.id)}>
            <MessageSquarePlus />
            {t.projects.newChat}
          </Link>
        </Button>
      )}
    </header>
  );
}

function ProjectSettingsSection({ project }: { project: Project }) {
  const { t } = useI18n();
  const router = useRouter();
  const patchProject = usePatchProject();
  const archiveProject = useArchiveProject();
  const restoreProject = useRestoreProject();
  const deleteProject = useDeleteProject();

  const [name, setName] = useState(project.name);
  // 与指令编辑器相同的调节合同:该部分被键入项目
  // id上(不是 updated_at ),因此
  // 重命名保存回转——或存档/重存状态翻转——不
  // 会重挂出场并丢弃飞行中键键盘。 被回转的名称
  // 会覆盖草稿 ONLY 而草稿仍然等同上弦值。
  const lastSyncedNameRef = useRef(project.name);
  useEffect(() => {
    const serverValue = project.name;
    const synced = lastSyncedNameRef.current;
    lastSyncedNameRef.current = serverValue;
    setName((current) => (current === synced ? serverValue : current));
  }, [project.name]);
  const [isDeleteDialogOpen, setIsDeleteDialogOpen] = useState(false);

  const trimmedName = name.trim();
  const canSave =
    trimmedName.length > 0 &&
    trimmedName !== project.name &&
    !patchProject.isPending;
  const isArchived = project.status === "archived";

  const handleRename = () => {
    if (!canSave) {
      return;
    }
    patchProject.mutate(
      { projectId: project.id, input: { name: trimmedName } },
      {
        onError: (error) => {
          toast.error(
            error instanceof Error && error.message
              ? error.message
              : t.common.renameFailed,
          );
        },
      },
    );
  };

  const handleArchiveToggle = () => {
    const mutation = isArchived ? restoreProject : archiveProject;
    const fallback = isArchived
      ? t.projects.restoreFailed
      : t.projects.archiveFailed;
    mutation.mutate(project.id, {
      onError: (error) => {
        toast.error(
          error instanceof Error && error.message ? error.message : fallback,
        );
      },
    });
  };

  const handleDelete = () => {
    deleteProject.mutate(project.id, {
      onSuccess: () => {
        router.push("/workspace/chats");
      },
      onError: (error) => {
        toast.error(
          error instanceof Error && error.message
            ? error.message
            : t.projects.deleteFailed,
        );
      },
    });
  };

  return (
    <section className="flex flex-col gap-4">
      <h2 className="text-muted-foreground text-sm font-medium">
        {t.projects.settings}
      </h2>
      <div className="flex flex-col gap-2">
        <label
          htmlFor="project-name-input"
          className="text-muted-foreground text-xs"
        >
          {t.projects.namePlaceholder}
        </label>
        <div className="flex items-center gap-2">
          <Input
            id="project-name-input"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={t.projects.namePlaceholder}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !isIMEComposing(e)) {
                e.preventDefault();
                handleRename();
              }
            }}
          />
          <Button variant="outline" disabled={!canSave} onClick={handleRename}>
            {t.common.save}
          </Button>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          disabled={archiveProject.isPending || restoreProject.isPending}
          onClick={handleArchiveToggle}
        >
          {isArchived ? <RotateCcw /> : <Archive />}
          {isArchived ? t.projects.restore : t.projects.archive}
        </Button>
        <Button
          variant="destructive"
          onClick={() => setIsDeleteDialogOpen(true)}
        >
          <Trash2 />
          {t.projects.deleteProject}
        </Button>
      </div>
      <Dialog open={isDeleteDialogOpen} onOpenChange={setIsDeleteDialogOpen}>
        <DialogContent className="sm:max-w-[425px]">
          <DialogHeader>
            <DialogTitle>{t.projects.deleteProject}</DialogTitle>
            <DialogDescription>
              {t.projects.deleteProjectConfirm}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setIsDeleteDialogOpen(false)}
            >
              {t.common.cancel}
            </Button>
            <Button
              variant="destructive"
              disabled={deleteProject.isPending}
              onClick={handleDelete}
            >
              {t.common.delete}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}

function ProjectInstructionsSection({ project }: { project: Project }) {
  const { t } = useI18n();
  const patchProject = usePatchProject();
  const configQuery = useProjectsConfig();
  // 网关号以422号执行
  // ``projects.instructions_max_bytes``,因此编辑
  // 器在来回前会屏蔽保存。而配置端点则无法使用(老网关)
  // ,倒回服务器默认状态并保留422号作为最后的后卫。
  const maxBytes =
    configQuery.data?.instructions_max_bytes ??
    PROJECTS_CONFIG_DEFAULT.instructions_max_bytes;
  const [instructions, setInstructions] = useState(project.instructions);
  // 上次服务器值是同步草稿的。 段落按键在工程 id(
  // 不是 updated_at ) 上， 因此保存的回移
  // 不会重挂编辑器。 而这个效果可以调节: 覆盖草稿
  // ONLY, 而它仍然等于最后的字节值( 用户自此没有
  // 打过字)。 保留了一个偏差的草稿， 服务器值成为新的
  // 未来比较的基线。
  const lastSyncedRef = useRef(project.instructions);
  useEffect(() => {
    const serverValue = project.instructions;
    const synced = lastSyncedRef.current;
    lastSyncedRef.current = serverValue;
    setInstructions((current) => (current === synced ? serverValue : current));
  }, [project.instructions]);

  const byteCount = utf8ByteLength(instructions);
  const overCap = byteCount > maxBytes;
  const isDirty = instructions !== project.instructions;
  const canSave = isDirty && !overCap && !patchProject.isPending;
  const showSaved = patchProject.isSuccess && !isDirty;

  const handleSave = () => {
    if (!canSave) {
      return;
    }
    patchProject.mutate(
      { projectId: project.id, input: { instructions } },
      {
        onError: (error) => {
          toast.error(
            error instanceof Error && error.message
              ? error.message
              : t.projects.instructionsSaveFailed,
          );
        },
      },
    );
  };

  return (
    <section className="flex flex-col gap-2">
      <label
        htmlFor="project-instructions-input"
        className="text-muted-foreground text-xs"
      >
        {t.projects.instructions}
      </label>
      <Textarea
        id="project-instructions-input"
        className="min-h-40"
        value={instructions}
        onChange={(e) => setInstructions(e.target.value)}
        placeholder={t.projects.instructionsPlaceholder}
        aria-invalid={overCap}
      />
      <div className="flex items-center justify-between gap-2">
        <p
          className={cn(
            "text-xs",
            overCap ? "text-destructive" : "text-muted-foreground",
          )}
        >
          {t.projects.instructionsByteCount(byteCount, maxBytes)}
        </p>
        <div className="flex items-center gap-2">
          {showSaved && (
            <span role="status" className="text-muted-foreground text-xs">
              {t.projects.instructionsSaved}
            </span>
          )}
          <Button variant="outline" disabled={!canSave} onClick={handleSave}>
            {t.common.save}
          </Button>
        </div>
      </div>
      {overCap && (
        <p role="alert" className="text-destructive text-xs">
          {t.projects.instructionsTooLong(maxBytes)}
        </p>
      )}
    </section>
  );
}
