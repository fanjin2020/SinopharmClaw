import { useMDXComponents as getThemeComponents } from "nextra-theme-docs"; // 下个主题博客或您的自定义主题

import { LocalizedCards } from "@/components/docs/localized-cards";
import { LocalizedDocsLink } from "@/components/docs/localized-mdx-components";

// 获取默认 MDX 组件
const themeComponents = getThemeComponents();

// 合并组件
export function useMDXComponents() {
  return {
    ...themeComponents,
    a: LocalizedDocsLink,
    Cards: LocalizedCards,
  };
}
