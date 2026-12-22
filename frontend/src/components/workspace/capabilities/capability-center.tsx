"use client";

import { useQuery } from "@tanstack/react-query";
import { BlocksIcon, SearchIcon, SparklesIcon } from "lucide-react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, useSyncExternalStore } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  api as studioApi,
  type Entry,
} from "@/components/workspace/skill-studio/api";
import { WorkspaceSidebarTrigger } from "@/components/workspace/workspace-sidebar-trigger";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { useI18n } from "@/core/i18n/hooks";
import { isStaticWebsiteOnly } from "@/core/static-mode";

const PluginGallery = dynamic(() =>
  import("./plugin-gallery").then((module) => module.PluginGallery),
);
const ExtensionGallery = dynamic(() =>
  import("./extension-gallery").then((module) => module.ExtensionGallery),
);
const SkillGallery = dynamic(() =>
  import("./skill-gallery").then((module) => module.SkillGallery),
);
// 在 React 更新目录之前，不要接受搜索输入。模
// 糊的重放更改可以将安装按钮移动到指向下和点击之间。
const subscribeHydration = () => () => undefined;
const clientHydrated = () => true;
const serverHydrated = () => false;

export function CapabilityCenter() {
  const hydrated = useSyncExternalStore(
    subscribeHydration,
    clientHydrated,
    serverHydrated,
  );
  const { t } = useI18n();
  const { user } = useAuth();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const requestedTab = params.get("tab");
  const tab =
    requestedTab === "skills" || requestedTab === "extensions"
      ? requestedTab
      : "plugins";
  const [query, setQuery] = useState("");
  const canRedirect =
    requestedTab === "database-sources" &&
    user?.system_role === "admin" &&
    !user.disabled &&
    !isStaticWebsiteOnly();
  useEffect(() => {
    if (canRedirect) router.replace(ADMIN_PAGES.systemSources);
  }, [canRedirect, router]);
  const studio = useQuery({
    queryKey: ["workspace-studio-apps", user?.id],
    enabled:
      tab === "skills" && !!user && !user.disabled && !isStaticWebsiteOnly(),
    queryFn: ({ signal }) =>
      studioApi<{ apps: Entry[] }>("", undefined, signal),
    retry: false,
  });
  const searchLabel = {
    extensions: t.extensions.search,
    skills: t.capabilities.searchSkills,
    plugins: t.capabilities.searchPlugins,
  }[tab];
  function changeTab(value: string) {
    setQuery("");
    router.replace(`${pathname}?tab=${value}`, { scroll: false });
  }
  return (
    <div className="bg-background flex h-full min-h-0 flex-col">
      <div className="text-muted-foreground flex h-14 shrink-0 items-center gap-3 border-b px-4 text-xs md:px-8">
        <WorkspaceSidebarTrigger className="md:hidden" />
        <span>{t.breadcrumb.workspace}</span>
        <span className="opacity-40">/</span>
        <span className="text-foreground">{t.capabilities.title}</span>
      </div>
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-7xl px-5 py-8 md:px-10 md:py-10">
          <header className="mb-8 flex flex-wrap items-end justify-between gap-5">
            <div>
              <h1 className="text-[28px] font-semibold tracking-tight">
                {t.capabilities.title}
              </h1>
              <p className="text-muted-foreground mt-2 text-sm leading-6">
                {t.capabilities.description}
              </p>
            </div>
            <div className="relative w-full md:w-72">
              <SearchIcon className="text-muted-foreground pointer-events-none absolute top-3 left-3 size-4" />
              <Input
                disabled={!hydrated}
                className="bg-muted/30 h-10 rounded-xl pl-9 shadow-none"
                aria-label={searchLabel}
                placeholder={searchLabel}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
          </header>
          <Tabs value={tab} onValueChange={changeTab} className="mb-7 border-b">
            <TabsList variant="line" className="h-12 gap-7">
              <TabsTrigger value="plugins" className="gap-2 px-1 pb-4 text-sm">
                <BlocksIcon className="size-4" />
                {t.capabilities.toolsAndIntegrations}
              </TabsTrigger>
              <TabsTrigger value="skills" className="gap-2 px-1 pb-4 text-sm">
                <SparklesIcon className="size-4" />
                {t.capabilities.skills}
              </TabsTrigger>
              <TabsTrigger
                value="extensions"
                className="gap-2 px-1 pb-4 text-sm"
              >
                {t.extensions.title}
              </TabsTrigger>
            </TabsList>
          </Tabs>
          {tab === "skills" && !!studio.data?.apps.length && (
            <Button size="sm" variant="outline" className="mb-4" asChild>
              <Link href="/workspace/capabilities/studio">
                {t.administration.navigation.studio}
              </Link>
            </Button>
          )}
          {tab === "extensions" ? (
            <ExtensionGallery query={query} />
          ) : tab !== "skills" ? (
            <PluginGallery query={query} />
          ) : (
            <SkillGallery query={query} />
          )}
        </div>
      </div>
    </div>
  );
}
