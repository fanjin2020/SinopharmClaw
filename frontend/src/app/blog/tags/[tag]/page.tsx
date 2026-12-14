import { notFound } from "next/navigation";

import { PostList } from "@/components/landing/post-list";
import {
  formatTagName,
  getBlogIndexData,
  getPreferredBlogLang,
} from "@/core/blog";
import { getI18n } from "@/core/i18n/server";

import { useMDXComponents as getMDXComponents } from "../../../../mdx-components";

// eslint-disable-next-line @typescript-eslint/unbound-method
const Wrapper = getMDXComponents().wrapper;

type TagProps = { params: Promise<{ tag: string }> };

export async function generateMetadata(props: TagProps) {
  const params = await props.params;
  return {
    title: formatTagName(params.tag),
    filePath: "blog/index.mdx",
  };
}

export default async function TagPage(props: TagProps) {
  const params = await props.params;
  const tag = params.tag;
  const { locale } = await getI18n();
  const { posts } = await getBlogIndexData(getPreferredBlogLang(locale), {
    tag,
  });

  if (posts.length === 0) {
    notFound();
  }

  const title = formatTagName(tag);

  return (
    <Wrapper
      toc={[]}
      metadata={{ title, filePath: "blog/index.mdx" }}
      sourceCode=""
    >
      <PostList
        title={title}
        description={`${posts.length} posts with the tag “${title}”`}
        posts={posts}
      />
    </Wrapper>
  );
}
