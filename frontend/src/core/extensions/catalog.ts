import type { Translations } from "@/core/i18n/locales/types";

import type { LoadedContribution } from "./registry";

// 发现元数据:目录条目从不入运行时模块加载器。
export const extensionCatalog = [
  {
    key: "agentTeams",
    package: "sinopharm-extension-agent-teams",
    namespace: "community.agent-teams",
  },
  {
    key: "bookmarks",
    package: "sinopharm-extension-bookmarks",
    namespace: "community.bookmarks",
    icon: "bookmark",
  },
  {
    key: "context",
    package: "sinopharm-extension-jev-context",
    namespace: "community.jev-context",
  },
  {
    key: "classify",
    package: "sinopharm-extension-jev-classify",
    namespace: "community.jev-classify",
  },
  {
    key: "screening",
    package: "sinopharm-extension-jev-screening",
    namespace: null,
  },
  {
    key: "workflows",
    package: "sinopharm-extension-workflows",
    namespace: "community.workflows",
  },
  {
    key: "reportSections",
    package: "sinopharm-extension-report-sections",
    namespace: "community.report-sections",
  },
  {
    key: "retrieval",
    package: "sinopharm-extension-retrieval",
    namespace: "example.retrieval",
  },
  {
    key: "knowledge",
    package: "sinopharm-extension-knowledge",
    namespace: null,
  },
  {
    key: "knowledgeManagement",
    package: "sinopharm-extension-knowledge-management",
    namespace: "knowledge-management",
  },
  {
    key: "knowledgePlatform",
    package: "sinopharm-extension-knowledge-platform",
    namespace: "knowledge-platform",
  },
  { key: "lightrag", package: "sinopharm-extension-lightrag", namespace: null },
  { key: "weknora", package: "sinopharm-extension-weknora", namespace: null },
  { key: "example", package: "sinopharm-extension-example", namespace: null },
] as const;

export interface ExtensionCatalogEntry {
  id: string;
  title: string;
  description: string;
  package?: string;
  guide?: string;
  icon?: string;
  loaded?: LoadedContribution;
}

export function extensionDirectory(
  loaded: LoadedContribution[],
  copy: Translations["extensions"]["catalog"],
  locale: "en-US" | "zh-CN" = "zh-CN",
): ExtensionCatalogEntry[] {
  const entries: ExtensionCatalogEntry[] = extensionCatalog.map((item) => ({
    id: item.namespace ?? `catalog/${item.key}`,
    ...copy[item.key],
    package: item.package,
    guide:
      locale === "en-US"
        ? "/en/docs/harness/extensions/operations"
        : "/zh/docs/harness/extensions/operations",
    icon: "icon" in item ? item.icon : undefined,
    loaded: loaded.find((entry) => entry.namespace === item.namespace),
  }));
  const known = new Set<string | null>(
    extensionCatalog.map((item) => item.namespace),
  );
  for (const entry of loaded) {
    if (known.has(entry.namespace)) continue;
    entries.push({
      id: entry.namespace,
      title: entry.title,
      description: entry.description,
      loaded: entry,
    });
  }
  return entries;
}
