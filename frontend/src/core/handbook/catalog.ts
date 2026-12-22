import { AUTH_DISABLED_USER } from "@/core/auth/auth-disabled-user";
import { STATIC_WEBSITE_USER } from "@/core/auth/static-user";
import type { User } from "@/core/auth/types";

export const HANDBOOK_PATH = "/workspace/handbook";

export const handbookGroups = [
  {
    title: "工作台",
    chapters: [
      { slug: "start", title: "总览与上手" },
      { slug: "workspace", title: "聊天、项目与报告" },
      { slug: "capabilities", title: "智能体、技能与插件" },
    ],
  },
  {
    title: "管理后台",
    chapters: [
      { slug: "organization", title: "组织、公司、部门与员工" },
      { slug: "permissions", title: "账号、角色与数据权限" },
      { slug: "applications", title: "应用、数据源与知识库" },
      { slug: "agents-routing", title: "智能体管理与智能调度" },
      { slug: "operations", title: "运行限制、用量、结算与审计" },
    ],
  },
  {
    title: "数据与业务分析",
    chapters: [
      { slug: "learning", title: "智能学习与字段字典" },
      { slug: "metrics", title: "指标、试算、联合分析与质量" },
      { slug: "studio", title: "业务技能工坊" },
    ],
  },
] as const;

export type HandbookChapter =
  (typeof handbookGroups)[number]["chapters"][number];

export const handbookChapters = handbookGroups.flatMap<HandbookChapter>(
  ({ chapters }) => chapters,
);

export function handbookHref(slug: HandbookChapter["slug"]) {
  return slug === "start" ? HANDBOOK_PATH : `${HANDBOOK_PATH}/${slug}`;
}

export function getHandbookChapter(path: string[] = []) {
  if (path.length > 1) return;
  return handbookChapters.find(({ slug }) => slug === (path[0] ?? "start"));
}

export function canReadHandbook(user: User | null | undefined) {
  return Boolean(
    user &&
    !user.disabled &&
    user.id !== AUTH_DISABLED_USER.id &&
    user.id !== STATIC_WEBSITE_USER.id,
  );
}
