import { ADMIN_PAGES } from "@/core/auth/workspace-administration";

export const applicationViews = [
  "overview",
  "sources",
  "knowledge",
  "metrics",
  "joint",
  "quality",
] as const;
export type ApplicationView = (typeof applicationViews)[number];

export function applicationView(value: string | null): ApplicationView {
  return applicationViews.find((view) => view === value) ?? "overview";
}

export const applicationSteps = [
  "overview",
  "sources",
  "knowledge",
  "quality",
] as const;
export type ApplicationStep = (typeof applicationSteps)[number];

export function applicationStep(view: ApplicationView): ApplicationStep {
  return view === "metrics" || view === "joint" ? "knowledge" : view;
}

export const dictionarySections = [
  "fields",
  "relations",
  "metrics",
  "check",
  "governance",
] as const;
export type DictionarySection = (typeof dictionarySections)[number];

export function dictionarySection(
  value: string | null,
): DictionarySection | undefined {
  return dictionarySections.find((section) => section === value);
}

export function withAdminScope(
  path: string,
  scope: {
    app?: string;
    view?: string;
    source?: string;
    metric?: string;
    tab?: string;
    section?: DictionarySection;
  },
) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(scope)) {
    if (value) params.set(key, value);
  }
  return params.size ? path + "?" + params.toString() : path;
}

export function applicationLink(
  view: ApplicationView,
  scope: {
    app?: string;
    source?: string;
    metric?: string;
    section?: DictionarySection;
  } = {},
) {
  return withAdminScope(ADMIN_PAGES.applications, {
    ...scope,
    view: view === "overview" ? undefined : view,
  });
}

// 管理页异步加载目录后才会挂载链接指向的对象。
export function scrollToLineageTarget(element: HTMLElement | null) {
  if (
    element &&
    window.location.hash === "#" + encodeURIComponent(element.id)
  ) {
    window.requestAnimationFrame(() =>
      element.scrollIntoView({ block: "nearest" }),
    );
  }
}
