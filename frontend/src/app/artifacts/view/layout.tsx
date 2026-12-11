import "katex/dist/katex.min.css";
import "streamdown/styles.css";

import { QueryClientProvider } from "@/components/query-client-provider";
import { I18nProvider } from "@/core/i18n/context";
import { detectLocaleServer } from "@/core/i18n/server";

export const dynamic = "force-dynamic";

/**
 * 独立出品出品窗口无色布局。
 *
 * 故意地不巢于 `/workspace`:这个路
 * 由在自己的浏览器窗口中打开，所以它想要和聊天页一
 * 样丰富的风格，但是它没有它的侧边栏/行脚外壳。
 *
 * 认证守护者住在页面中而不是这里。 排版不能读取 `searchParams`,
 * 而这条路线在查询字符串中包含它的全部目标 ——
 * 守卫这里会重新定向到 /login, 没有任何东西可以回溯。
 * 编号 AuthProvider 亦:本路线下无一写为 `useAuth`.
 */
export default async function ArtifactViewerLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  const locale = await detectLocaleServer();

  return (
    <I18nProvider initialLocale={locale}>
      <QueryClientProvider>{children}</QueryClientProvider>
    </I18nProvider>
  );
}
