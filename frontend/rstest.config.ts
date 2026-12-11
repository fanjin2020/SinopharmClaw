import { resolve } from "path";

import { pluginReact } from "@rsbuild/plugin-react";
import { defineConfig } from "@rstest/core";

// 建筑线路在项目之间是相同的。只有环
// 境，而且每个索赔的归档情况各不相同。
const shared = {
  plugins: [pluginReact()],
  resolve: {
    alias: {
      "@": resolve(__dirname, "src"),
    },
  },
  output: {
    // 将进口 KaTeX CSS 作为副作用。这些包包的装入使
    // Rsbuild 处理程序 CSS 能够导入而不是节点试图加载它。
    // Nextra的客户端图标也使用需要捆绑的无扩展导入。
    bundleDependencies: ["streamdown", "katex", "nextra"],
  },
};

export default defineConfig({
  projects: [
    {
      ...shared,
      name: "node",
      include: ["tests/unit/**/*.test.ts", "tests/unit/**/*.test.tsx"],
      // A DOM 环境大约花费了这个套房的运行时)3x,
      // 因此几乎构成它全部的纯逻辑测试停留在节点上，只
      // 有 `*.dom.test.*` 支付文件费用。
      exclude: { patterns: ["**/*.dom.test.*"], override: false },
    },
    {
      ...shared,
      name: "dom",
      testEnvironment: "happy-dom",
      include: ["tests/unit/**/*.dom.test.ts", "tests/unit/**/*.dom.test.tsx"],
    },
  ],
});
