// 现有告警按路径和规则逐项核对，避免总数下降时掩盖另一处回归。
import { ESLint } from "eslint";
import { readFile } from "node:fs/promises";
import { relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const baseline = JSON.parse(
  await readFile(new URL("./lint-baseline.json", import.meta.url), "utf8"),
);
const eslint = new ESLint({ cwd: root });
const results = await eslint.lintFiles([".", "**/*.ts", "**/*.tsx"]);
const formatter = await eslint.loadFormatter("stylish");
const output = await formatter.format(results);
if (output) console.log(output);
let errors = 0;
let extra = 0;
for (const result of results) {
  errors += result.errorCount;
  const path = relative(root, result.filePath).split(sep).join("/");
  const counts = new Map();
  for (const m of result.messages) {
    if (m.severity !== 1) continue;
    const rule = m.ruleId ?? "unclassified";
    counts.set(rule, (counts.get(rule) ?? 0) + 1);
  }
  for (const [rule, count] of counts) {
    const allowed = baseline[path]?.[rule] ?? 0;
    if (count > allowed) {
      extra += count - allowed;
      console.error(
        `${path} 的 ${rule} 告警从 ${allowed} 增至 ${count}，请核查新增位置。`,
      );
    }
  }
}
if (errors || extra) process.exitCode = 1;
