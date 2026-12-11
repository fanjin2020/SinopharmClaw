import { formatDistanceToNow } from "date-fns";
import { enUS as dateFnsEnUS, zhCN as dateFnsZhCN } from "date-fns/locale";

import { detectLocale, normalizeLocale, type Locale } from "@/core/i18n";
import { getLocaleFromCookie } from "@/core/i18n/cookies";

function getDateFnsLocale(locale: Locale) {
  switch (locale) {
    case "zh-CN":
      return dateFnsZhCN;
    case "en-US":
    default:
      return dateFnsEnUS;
  }
}

export function formatTimeAgo(date: Date | string | number, locale?: Locale) {
  const savedLocale = locale ?? getLocaleFromCookie();
  const effectiveLocale =
    (savedLocale ? normalizeLocale(savedLocale) : null) ??
    // 回退当饼干缺失(或第一次渲染时)
    detectLocale();
  // 防止无效/空时间戳 e.g. 后端返回"",用于
  // lastUpdated 没有记忆时——日期-fns会将"无效时间
  // 值"投出 `new Date("")`. 返回中性占位符。
  const parsed = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(parsed.getTime())) {
    return "-";
  }
  return formatDistanceToNow(parsed, {
    addSuffix: true,
    locale: getDateFnsLocale(effectiveLocale),
  });
}
