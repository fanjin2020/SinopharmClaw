import { afterEach, expect, test, rs } from "@rstest/core";

const original = process.env.NEXT_PUBLIC_APP_VERSION;

afterEach(() => {
  rs.resetModules();
  if (original === undefined) {
    delete process.env.NEXT_PUBLIC_APP_VERSION;
  } else {
    process.env.NEXT_PUBLIC_APP_VERSION = original;
  }
});

test("aboutMarkdown heading interpolates the app version", async () => {
  process.env.NEXT_PUBLIC_APP_VERSION = "9.9.9-test";
  const { aboutMarkdown } =
    await import("@/components/workspace/settings/about-content");
  // 标题链接文本带有版本印章。
  expect(aboutMarkdown).toContain("[About DeerFlow 9.9.9-test]");
  // 承认书中的里程碑副本是指1.0/2.0
  // 产品世代，必须 NOT 参数化。
  expect(aboutMarkdown).toContain("DeerFlow 1.0 and 2.0");
});

test("aboutMarkdown heading reflects the package version when env is unset", async () => {
  delete process.env.NEXT_PUBLIC_APP_VERSION;
  const { APP_VERSION } = await import("@/version");
  const { aboutMarkdown } =
    await import("@/components/workspace/settings/about-content");
  // 正:标题带有真实解析的版本。它捕获了空或未定义 APP_VERSION
  // 插值 `About DeerFlow ]` /
  // `About DeerFlow undefined]`,而不仅仅是去除旧的字元。
  expect(aboutMarkdown).toContain(`[About DeerFlow ${APP_VERSION}]`);
});
