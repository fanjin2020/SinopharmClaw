import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { ArtifactViewer } from "@/components/workspace/artifacts/artifact-viewer";
import {
  artifactViewerTitle,
  buildArtifactViewerURL,
  parseArtifactViewerQuery,
  requiresAuthenticatedViewer,
  type ArtifactViewerTarget,
} from "@/core/artifacts/viewer";
import { getServerSideUser } from "@/core/auth/server";
import {
  ACCOUNT_DISABLED_LOGIN_URL,
  assertNever,
  buildLoginUrl,
} from "@/core/auth/types";
import { getI18n } from "@/core/i18n/server";

const POST_LOGIN_FALLBACK = "/workspace";

type ArtifactViewerPageProps = {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
};

export async function generateMetadata({
  searchParams,
}: ArtifactViewerPageProps): Promise<Metadata> {
  const target = parseArtifactViewerQuery(await searchParams);
  return { title: artifactViewerTitle(target?.filepath) };
}

/**
 * 打开窗户，把产物穿过一个再登录。
 *
 * 单是 `ARTIFACT_VIEWER_ROUTE`
 * 就无法识别任何信息——目标完全在查询字符串中——所以
 * 一个已过期的会话必须将完整的地址带入 `next`,或
 * 者用户在默认的工作空间上着陆，无法返回他们打开的文档。
 */
async function requireViewerAccess(target: ArtifactViewerTarget | null) {
  if (target && !requiresAuthenticatedViewer(target)) {
    return;
  }
  const result = await getServerSideUser();
  switch (result.tag) {
    case "authenticated":
      return;
    case "unauthenticated":
      redirect(
        buildLoginUrl(
          target ? buildArtifactViewerURL(target) : POST_LOGIN_FALLBACK,
        ),
      );
    case "account_disabled":
      // 编号 `next`:一个已停用账户不能重新签名以收回。
      redirect(ACCOUNT_DISABLED_LOGIN_URL);
    case "needs_setup":
    case "system_setup_required":
      redirect("/setup");
    case "config_error":
      throw new Error(result.message);
    case "gateway_unavailable":
      // 朗德反正:取景者用下载链接来显示
      // 自己的负载失败，这把将一个已脱开
      // 的窗口跳到用户没有要求的一页上。
      return;
    default:
      assertNever(result);
  }
}

export default async function ArtifactViewerPage({
  searchParams,
}: ArtifactViewerPageProps) {
  const target = parseArtifactViewerQuery(await searchParams);
  await requireViewerAccess(target);

  if (!target) {
    const { t } = await getI18n();
    return (
      <main className="flex h-screen items-center justify-center p-6">
        <p className="text-muted-foreground text-sm">
          {t.artifactPreview.missingTarget}
        </p>
      </main>
    );
  }

  return (
    <ArtifactViewer
      filepath={target.filepath}
      threadId={target.threadId}
      isMock={target.isMock}
    />
  );
}
