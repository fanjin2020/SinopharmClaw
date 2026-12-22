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

export function withAdminScope(
  path: string,
  scope: {
    app?: string;
    view?: string;
    source?: string;
    metric?: string;
    tab?: string;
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
  scope: { app?: string; source?: string; metric?: string } = {},
) {
  return withAdminScope(ADMIN_PAGES.applications, {
    ...scope,
    view: view === "overview" ? undefined : view,
  });
}
