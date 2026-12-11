import type { Locale } from "./locale";
import { enUS } from "./locales/en-US";
import type { Translations } from "./locales/types";
import { zhCN } from "./locales/zh-CN";

// 翻译词典包含有物功能，因此它们
// 必须在客户端组件内选择，而不
// 是通过 RSC 边界来序列化。
export const clientTranslations: Record<Locale, Translations> = {
  "en-US": enUS,
  "zh-CN": zhCN,
};
