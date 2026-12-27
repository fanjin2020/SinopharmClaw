"use client";

import {
  DownloadIcon,
  LoaderIcon,
  SparklesIcon,
  Trash2Icon,
  UploadIcon,
} from "lucide-react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import {
  type ChangeEvent,
  type ReactNode,
  useMemo,
  useRef,
  useState,
} from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { RuntimePreferencesDialog } from "@/components/workspace/settings/runtime-preferences";
import { useAgents } from "@/core/agents/hooks";
import type { Agent } from "@/core/agents/types";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import {
  formatSkillSecurityFindings,
  MAX_SKILL_ARCHIVE_UPLOAD_BYTES,
  SkillRequestError,
} from "@/core/skills/api";
import {
  useEnableSkill,
  useSkills,
  useUploadSkillArchive,
} from "@/core/skills/hooks";
import type { Skill } from "@/core/skills/type";
import { env } from "@/env";

import { CapabilityCard, CapabilityIcon } from "./capability-card";
import { SkillAgentAccess } from "./skill-agent-access";
import { canDeleteSkill, SkillDeleteDialog } from "./skill-delete-dialog";
import { SkillDiagnostics } from "./skill-diagnostics";
import { SkillLibrary, SkillContent, BuiltinAction } from "./skill-library";
import { presentSkill, skillTitle } from "./skill-presentation";

const SkillHistoryDialog = dynamic(() => import("./skill-history-dialog"), {
  ssr: false,
});

const SkillExportDialog = dynamic(() => import("./skill-export-dialog"), {
  ssr: false,
});

// 共享技能独立加载。个人目录失败、没有安装技能时，仍应能打开获分配的智能体。
function useSharedSkills(query: string, enabled: boolean) {
  const { agents, error, refetch, isLoading } = useAgents(enabled);
  const { locale, t } = useI18n();
  const search = query.trim().toLowerCase();
  const groups = agents
    .filter((agent) => agent.is_assigned)
    .map((agent) => ({
      agent,
      skills: (agent.assigned_skills ?? []).filter((skill) =>
        [
          agent.display_name,
          skill.name,
          skillTitle(skill.name, locale, skill.category),
          skill.description,
        ]
          .join(" ")
          .toLowerCase()
          .includes(search),
      ),
    }))
    .filter(
      ({ skills, agent }) =>
        skills.length > 0 || (!search && agent.assigned_skills !== undefined),
    );
  if (!enabled) return { agents, shared: null };
  if (error)
    return {
      agents,
      shared: (
        <div role="alert" className="flex items-center gap-2 text-sm">
          {locale === "en-US"
            ? "Could not load agent skills."
            : "智能体技能加载失败。"}
          <Button size="sm" variant="outline" onClick={() => void refetch()}>
            {t.extensions.retry}
          </Button>
        </div>
      ),
    };
  if (isLoading)
    return {
      agents,
      shared: (
        <p className="text-muted-foreground text-sm">{t.common.loading}</p>
      ),
    };
  if (!groups.length) return { agents, shared: null };
  return {
    agents,
    shared: (
      <section className="bg-muted/25 space-y-3 rounded-xl border p-4">
        <h3 className="text-sm font-semibold">
          {locale === "en-US"
            ? "Skills shared through agents"
            : "智能体共享技能"}
        </h3>
        <p className="text-muted-foreground text-xs">
          {locale === "en-US"
            ? "Open an agent to use its read-only skills. Your own data permissions apply."
            : "点击智能体名称即可使用。技能由创建者维护，查询仍按你的数据权限执行。"}
        </p>
        {groups.map(({ agent, skills }) => (
          <div key={agent.name} className="space-y-2">
            <a
              href={`/workspace/agents/${encodeURIComponent(agent.name)}/chats/new`}
              className="text-primary text-sm font-medium underline underline-offset-4"
            >
              {agent.display_name ?? agent.name}
            </a>
            <span className="text-muted-foreground ml-2 text-xs">
              {skills.length} {locale === "en-US" ? "skills" : "项技能"}
            </span>
            <div className="flex flex-wrap gap-1.5">
              {!skills.length && (
                <p className="text-muted-foreground text-xs">
                  {locale === "en-US"
                    ? "No shared skills available."
                    : "当前没有可用的共享技能，请联系创建者核对绑定及启用状态。"}
                </p>
              )}
              {skills.map((skill) => (
                <span
                  key={skill.name}
                  title={skill.name + " · " + skill.description}
                  className="bg-background rounded-md border px-2 py-1 text-xs break-all"
                >
                  {skillTitle(skill.name, locale, skill.category)}
                </span>
              ))}
            </div>
          </div>
        ))}
      </section>
    ),
  };
}

export function SkillGallery({ query = "" }: { query?: string } = {}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { skills, isLoading, error, refetch } = useSkills();
  const { agents, shared } = useSharedSkills(
    query,
    !!user && env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true",
  );
  const adminRequired =
    error instanceof SkillRequestError && error.isAdminRequired;
  return (
    <div>
      {(isLoading || error) &&
        user?.system_role === "admin" &&
        env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
          <SkillDiagnostics key={user.id} userId={user.id} />
        )}
      {(isLoading || error) && shared}
      {isLoading ? (
        <div className="text-muted-foreground text-sm">{t.common.loading}</div>
      ) : adminRequired ? (
        <div className="text-muted-foreground text-sm">
          {t.settings.skills.adminRequired}
        </div>
      ) : error ? (
        <div>
          {t.common.error} {error.message}
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            {t.extensions.retry}
          </Button>
        </div>
      ) : (
        <SkillList
          key={user?.id}
          skills={skills}
          query={query}
          agents={agents}
          shared={shared}
        />
      )}
    </div>
  );
}

function SkillList({
  skills,
  query,
  agents,
  shared,
}: {
  skills: Skill[];
  query: string;
  agents: Agent[];
  shared: ReactNode;
}) {
  const { t, locale } = useI18n();
  const router = useRouter();
  function sourceLabel(skill: Skill) {
    if (skill.category === "public") return t.capabilities.builtin;
    if (skill.category === "custom") return t.capabilities.custom;
    if (skill.category === "integrations")
      return t.capabilities.integrationSkills;
    return t.capabilities.sharedSkills;
  }

  const { user } = useAuth();
  const isAdmin = user?.system_role === "admin";
  const [deleteName, setDeleteName] = useState<string | null>(null);
  const [exportName, setExportName] = useState<string | null>(null);
  const [historyName, setHistoryName] = useState<string | null>(null);
  const canManageHistory = (name: string) =>
    isAdmin &&
    env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" &&
    skills.some(
      (item) =>
        item.name === name && item.category === "custom" && item.editable,
    );
  const [filter, setFilter] = useState<string>("custom");
  const [accessName, setAccessName] = useState<string | null>(null);
  const accessSkill = skills.find((item) => item.name === accessName);
  const { mutate: enableSkill, isPending: isEnabling } = useEnableSkill();
  const [selectedSkill, setSelectedSkill] = useState<Skill | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { mutateAsync: uploadSkillArchive, isPending: isUploading } =
    useUploadSkillArchive();
  const isArchiveUploadDisabled =
    isUploading || !isAdmin || env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true";
  const filteredSkills = useMemo(
    () =>
      skills
        .filter((skill) => {
          const presented = presentSkill(skill, locale);
          return (
            (filter === "all" ||
              skill.category === filter ||
              (filter === "custom" &&
                skill.category === "public" &&
                skill.enabled)) &&
            `${skill.name} ${skill.description} ${presented.title} ${presented.description}`
              .toLowerCase()
              .includes(query.trim().toLowerCase())
          );
        })
        .sort((a, b) =>
          filter === "custom"
            ? Number(b.category === "custom") - Number(a.category === "custom")
            : 0,
        ),
    [skills, filter, query, locale],
  );
  const handleCreateSkill = () => {
    router.push("/workspace/chats/new?mode=skill");
  };
  const handleSkillArchive = async (event: ChangeEvent<HTMLInputElement>) => {
    if (isUploading) {
      event.target.value = "";
      return;
    }
    const archive = event.target.files?.[0];
    event.target.value = "";
    if (!archive) return;
    if (!archive.name.toLowerCase().endsWith(".skill")) {
      toast.error(t.settings.skills.invalidArchive);
      return;
    }
    if (archive.size > MAX_SKILL_ARCHIVE_UPLOAD_BYTES) {
      toast.error(t.settings.skills.archiveTooLarge);
      return;
    }

    try {
      const result = await uploadSkillArchive(archive);
      if (result.success) {
        toast.success(result.message);
        setFilter("custom");
      } else {
        toast.error(result.message || t.settings.skills.installFailed);
      }
    } catch (error) {
      if (error instanceof SkillRequestError && error.isAdminRequired) {
        toast.error(t.settings.skills.installAdminRequired);
      } else if (error instanceof SkillRequestError && error.status === 413) {
        toast.error(t.settings.skills.archiveTooLarge);
      } else if (
        error instanceof SkillRequestError &&
        error.findings.length > 0
      ) {
        toast.error(error.message, {
          description: (
            <span className="whitespace-pre-line">
              {formatSkillSecurityFindings(error.findings)}
            </span>
          ),
        });
      } else {
        toast.error(
          error instanceof Error
            ? error.message
            : t.settings.skills.installFailed,
        );
      }
    }
  };
  function deleteButton(skill: Skill) {
    if (
      skill.category === "public" &&
      isAdmin &&
      env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true"
    )
      return (
        <BuiltinAction
          name={skill.name}
          onChanged={() => setSelectedSkill(null)}
        />
      );
    if (
      !canDeleteSkill(
        skill,
        isAdmin,
        env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true",
      )
    )
      return null;
    return (
      <Button
        size="sm"
        variant="ghost"
        className="text-destructive hover:text-destructive h-8 text-xs"
        disabled={isEnabling || isUploading}
        aria-label={`${t.settings.skills.deleteSkill} ${skill.name}`}
        onClick={() => {
          setSelectedSkill(null);
          setDeleteName(skill.name);
        }}
      >
        <Trash2Icon className="size-3.5" />
        {t.settings.skills.deleteSkill}
      </Button>
    );
  }
  const toolbar = (reload: ReactNode) => (
    <header className="mt-2 flex flex-wrap items-center justify-between gap-3">
      <Tabs value={filter} onValueChange={setFilter}>
        <TabsList className="bg-muted/50 h-9 rounded-lg">
          <TabsTrigger value="public" className="rounded-md px-3 text-xs">
            {t.capabilities.builtin}
          </TabsTrigger>
          <TabsTrigger value="community" className="rounded-md px-3 text-xs">
            {t.capabilities.community}
          </TabsTrigger>
          <TabsTrigger value="custom" className="rounded-md px-3 text-xs">
            {t.capabilities.custom}
          </TabsTrigger>
          <TabsTrigger value="all" className="rounded-md px-3 text-xs">
            {t.capabilities.allSkills}
          </TabsTrigger>
        </TabsList>
      </Tabs>
      <div
        className="flex max-w-full flex-wrap items-center gap-2"
        data-testid="skill-actions"
      >
        <RuntimePreferencesDialog section="skills" />
        {reload}
        {env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
          <SkillLibrary admin={isAdmin} />
        )}
        <input
          ref={fileInputRef}
          type="file"
          accept=".skill"
          disabled={isArchiveUploadDisabled}
          className="sr-only"
          onChange={handleSkillArchive}
        />
        {isAdmin && (
          <Button
            size="sm"
            variant="outline"
            disabled={isArchiveUploadDisabled}
            onClick={() => fileInputRef.current?.click()}
          >
            {isUploading ? (
              <LoaderIcon className="size-4 animate-spin" />
            ) : (
              <UploadIcon className="size-4" />
            )}
            {isUploading
              ? t.settings.skills.installingArchive
              : t.settings.skills.installFromFile}
          </Button>
        )}
        <Button size="sm" onClick={handleCreateSkill}>
          <SparklesIcon className="size-4" />
          {t.settings.skills.createSkill}
        </Button>
      </div>
    </header>
  );
  return (
    <div className="flex w-full flex-col gap-4">
      {accessSkill && (
        <SkillAgentAccess
          key={accessSkill.name}
          skill={accessSkill}
          agents={agents}
          onClose={() => setAccessName(null)}
        />
      )}
      {deleteName &&
        isAdmin &&
        env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
          <SkillDeleteDialog
            name={deleteName}
            userId={user.id}
            onClose={() => setDeleteName(null)}
          />
        )}
      {user && historyName && canManageHistory(historyName) && (
        <SkillHistoryDialog
          key={`${user.id}:${historyName}`}
          userId={user.id}
          name={historyName}
          onClose={() => setHistoryName(null)}
        />
      )}
      {exportName &&
        isAdmin &&
        env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
          <SkillExportDialog
            key={`${user.id}:${exportName}`}
            name={exportName}
            onClose={() => setExportName(null)}
          />
        )}
      <div>
        <h2 className="text-base font-semibold">
          {t.capabilities.availableSkills}
        </h2>
        <p className="text-muted-foreground mt-1.5 text-sm">
          {t.capabilities.skillHint}
        </p>
      </div>
      {isAdmin && env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" ? (
        <SkillDiagnostics
          key={user.id}
          userId={user.id}
          renderToolbar={toolbar}
        />
      ) : (
        toolbar(null)
      )}
      {shared}
      {query.trim() &&
      (filter === "community" || filteredSkills.length === 0) ? (
        shared ? null : (
          <div className="text-muted-foreground py-20 text-center text-sm">
            {t.capabilities.noResults}
          </div>
        )
      ) : filter === "community" ? (
        <Empty className="mt-5 rounded-2xl border border-dashed py-20">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <SparklesIcon />
            </EmptyMedia>
            <EmptyTitle>{t.capabilities.communityTitle}</EmptyTitle>
            <EmptyDescription>
              {t.capabilities.communityDescription}
            </EmptyDescription>
          </EmptyHeader>
          {isAdmin && (
            <EmptyContent>
              <Button
                variant="outline"
                disabled={isArchiveUploadDisabled}
                onClick={() => fileInputRef.current?.click()}
              >
                <UploadIcon />
                {t.settings.skills.installFromFile}
              </Button>
            </EmptyContent>
          )}
        </Empty>
      ) : filteredSkills.length === 0 ? (
        shared ? null : (
          <EmptySkill onCreateSkill={handleCreateSkill} />
        )
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {filteredSkills.map((skill) => {
            const presentation = presentSkill(skill, locale);
            return (
              <CapabilityCard
                key={skill.name}
                name={presentation.title}
                description={presentation.description}
                label={sourceLabel(skill)}
                icon={
                  <CapabilityIcon
                    name={skill.name}
                    skill
                    icon={presentation.icon}
                  />
                }
                status={
                  <>
                    <span
                      className={
                        skill.enabled
                          ? "size-1.5 rounded-full bg-emerald-500"
                          : "bg-muted-foreground/40 size-1.5 rounded-full"
                      }
                    />
                    {skill.enabled
                      ? t.capabilities.enabled
                      : t.capabilities.disabled}
                  </>
                }
                onDetails={() => setSelectedSkill(skill)}
                detailsLabel={`${t.capabilities.details} ${presentation.title}`}
              >
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-8 text-xs"
                  onClick={() => setSelectedSkill(skill)}
                >
                  {t.capabilities.details}
                </Button>
                {user &&
                  env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" &&
                  (skill.category === "public" ||
                    (skill.category === "custom" && skill.editable)) &&
                  (isAdmin || agents.some((agent) => !agent.is_assigned)) && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-8 text-xs"
                      aria-label={
                        (locale === "en-US"
                          ? "Configure access "
                          : "配置权限 ") + presentation.title
                      }
                      onClick={() => setAccessName(skill.name)}
                      disabled={
                        isEnabling ||
                        (!skill.enabled &&
                          !agents.some(
                            (agent) =>
                              !agent.is_assigned &&
                              agent.skills?.includes(skill.name),
                          ))
                      }
                    >
                      {locale === "en-US" ? "Configure access" : "配置权限"}
                    </Button>
                  )}
                {deleteButton(skill)}
                <Switch
                  aria-label={`${t.capabilities.skillEnabled} ${skill.name}`}
                  checked={skill.enabled}
                  disabled={
                    env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true" ||
                    !isAdmin ||
                    isEnabling
                  }
                  onCheckedChange={(enabled) =>
                    enableSkill(
                      { skillName: skill.name, enabled },
                      { onError: (error) => toast.error(error.message) },
                    )
                  }
                />
              </CapabilityCard>
            );
          })}
        </div>
      )}
      <Dialog
        open={selectedSkill !== null}
        onOpenChange={(open) => !open && setSelectedSkill(null)}
      >
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
          {selectedSkill && (
            <>
              <DialogHeader>
                <CapabilityIcon
                  name={selectedSkill.name}
                  skill
                  icon={presentSkill(selectedSkill, locale).icon}
                />
                <DialogTitle className="mt-3">
                  {presentSkill(selectedSkill, locale).title}
                </DialogTitle>
                <DialogDescription className="font-mono text-xs">
                  {selectedSkill.name}
                </DialogDescription>
              </DialogHeader>
              <div className="text-muted-foreground text-sm leading-7 whitespace-pre-wrap">
                {selectedSkill.description}
              </div>
              {env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" &&
                (selectedSkill.category === "custom" ||
                  selectedSkill.category === "public") && (
                  <SkillContent
                    key={selectedSkill.name}
                    name={selectedSkill.name}
                    category={selectedSkill.category}
                    historyButton={
                      canManageHistory(selectedSkill.name) && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setHistoryName(selectedSkill.name);
                            setSelectedSkill(null);
                          }}
                        >
                          {t.settings.skills.historyTitle}
                        </Button>
                      )
                    }
                    onChanged={() => setSelectedSkill(null)}
                  />
                )}
              <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
                <span className="text-muted-foreground text-xs">
                  {selectedSkill.license || sourceLabel(selectedSkill)}
                </span>
                <div className="flex gap-2">
                  {deleteButton(selectedSkill)}
                  {isAdmin && selectedSkill.category === "custom" && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true"}
                      onClick={() => {
                        setExportName(selectedSkill.name);
                        setSelectedSkill(null);
                      }}
                    >
                      <DownloadIcon className="size-4" />
                      {t.settings.skills.exportSkill}
                    </Button>
                  )}
                </div>
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function EmptySkill({ onCreateSkill }: { onCreateSkill: () => void }) {
  const { t } = useI18n();
  return (
    <Empty>
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <SparklesIcon />
        </EmptyMedia>
        <EmptyTitle>{t.settings.skills.emptyTitle}</EmptyTitle>
        <EmptyDescription>
          {t.settings.skills.emptyDescription}
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Button onClick={onCreateSkill}>{t.settings.skills.emptyButton}</Button>
      </EmptyContent>
    </Empty>
  );
}
