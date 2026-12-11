import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "@rstest/core";

test("the lockfile excludes xmldom versions affected by GHSA-965w-775f-mr7g", () => {
  const lockfile = readFileSync(
    resolve(process.cwd(), "pnpm-lock.yaml"),
    "utf8",
  );
  const versions = Array.from(
    lockfile.matchAll(/^  '@xmldom\/xmldom@([^']+)':/gm),
    (match) => match[1]!,
  );

  // 如果Nextra 放弃了它的 XML 解析器，则依赖性可以完全消失。
  for (const version of versions) {
    expect(version).not.toMatch(/^0\.9\.(?:[0-9]|10|11)(?:$|[(-])/);
  }
});
