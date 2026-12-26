import { readFileSync, readdirSync, realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

import ts from "typescript";

// 这些传输有独立协议或接收浏览器本地资源。检查匹配到的具体调用，
// 同一文件新增的网关请求仍必须走契约。
const contract = readFileSync(
  new URL("../src/core/api/openapi-contract.ts", import.meta.url),
  "utf8",
);
const businessRoutes = Array.from(
  contract.matchAll(/^\s*"([^"]+)":\s*\{\s*methods:\s*(\[[^\]]+\])/gm),
  ([, path, methods]) => {
    const pattern = path
      .split(/(\{[^}]+\})/)
      .map((part) =>
        part.startsWith("{")
          ? "[^/{}]+"
          : part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
      )
      .join("");
    return {
      pattern: new RegExp("^" + pattern + "$"),
      methods: JSON.parse(methods),
      length: path.replace(/\{[^}]+\}/g, "").length,
    };
  },
).sort((a, b) => b.length - a.length);
if (!businessRoutes.length) throw new Error("无法加载网关契约，请检查生成格式");

// 检查可以静态确定的路径。运行期组装的动态参数仍由类型检查和网关逐段校验。
function verifyBusinessCall(node, aliases, path, record) {
  if (!ts.isCallExpression(node) || !ts.isIdentifier(node.expression)) return;
  const name = aliases.get(node.expression.text) ?? node.expression.text;
  const [target, options] = node.arguments;
  if (!target || !ts.isStringLiteralLike(target)) return;
  let url = target.text,
    method = "GET";
  if (name === "directoryApi") {
    url = "/api/v1/admin/" + url;
    if (options && !ts.isStringLiteralLike(options)) return;
    method = options?.text ?? method;
  } else if (name === "api" && path.includes("skill-studio/")) {
    url = "/api/v1/skill-studio" + url;
    if (options && options.getText() !== "undefined") method = "POST";
  } else if (name === "gatewayFetchRelative") {
    if (options && !ts.isObjectLiteralExpression(options)) return;
    const attr = options?.properties?.find(
      (p) => p.name?.getText() === "method",
    );
    if (attr && !ts.isStringLiteralLike(attr.initializer)) return;
    method = attr?.initializer?.text?.toUpperCase() ?? method;
  } else return;
  const pathname = url.split("?")[0];
  const match = businessRoutes.find((r) => r.pattern.test(pathname));
  if (!match?.methods.includes(method))
    record(
      node,
      "请求路径、方法或参数与网关契约不符 " + method + " " + pathname,
    );
}

const directFetch = new Map([
  ["core/api/fetcher.ts", new Set(["input"])],
  ["core/api/gateway-request.ts", new Set(["url"])],
  ["core/api/gateway-relative.ts", new Set(["url"])],
  [
    "core/api/static-response.ts",
    new Set(["newURL(`/mock/api/${path}`,origin).href"]),
  ],
  ["core/artifacts/loader.ts", new Set(["url"])],
  ["components/ai-elements/prompt-input.tsx", new Set(["url"])],
  ["components/landing/star-counter.tsx", new Set(['"/github-stars"'])],
  ["core/uploads/prompt-input-files.ts", new Set(["filePart.url"])],
  ["core/api/api-client.ts", new Set(["...args"])],
  [
    "core/capabilities/static.ts",
    new Set(["newURL(`/mock/api/${path}`,origin).href"]),
  ],
  [
    "core/threads/static-demo.ts",
    new Set(["`/demo/threads/${encodeURIComponent(threadId)}/thread.json`"]),
  ],
  [
    "app/mock/api/threads/[thread_id]/artifacts/[[...artifact_path]]/route.ts",
    new Set(["newURL(publicPath,request.nextUrl.origin).toString()"]),
  ],
  [
    "app/mock/api/threads/[thread_id]/history/route.ts",
    new Set([
      "newURL(`/demo/threads/${encodeURIComponent(threadId)}/thread.json`,request.nextUrl.origin)",
    ]),
  ],
  [
    "app/mock/api/threads/search/route.ts",
    new Set([
      "newURL(`/demo/threads/${encodeURIComponent(threadId)}/thread.json`,origin)",
    ]),
  ],
]);

// 单独保留 WebSocket、静态演示和可配置源地址的入口。
const gatewayOriginUsers = new Set([
  "core/api/gateway-path.ts",
  "core/api/gateway-relative.ts",
  "core/api/gateway-request.ts",
  "core/api/static-response.ts",
  "core/artifacts/utils.ts",
  "components/workspace/browser-view/api.ts",
]);

function walk(directory, prefix = "") {
  const failures = [];
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = prefix + entry.name;
    const absolute = new URL(
      entry.name + (entry.isDirectory() ? "/" : ""),
      directory,
    );
    if (entry.isDirectory()) {
      failures.push(...walk(absolute, path + "/"));
      continue;
    }
    if (!/\.[cm]?[jt]sx?$/.test(path)) continue;
    failures.push(...inspect(path, readFileSync(absolute, "utf8")));
  }
  return failures;
}

export function inspect(path, source) {
  const tree = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true);
  const findings = [];
  const record = (node, message) => {
    const line = tree.getLineAndCharacterOfPosition(node.getStart(tree)).line;
    findings.push(`${path}:${line + 1}: ${message}`);
  };
  const aliases = new Map();
  function visit(node) {
    verifyBusinessCall(node, aliases, path, record);
    if (ts.isImportSpecifier(node)) {
      if (node.propertyName)
        aliases.set(node.name.text, node.propertyName.text);
      const name = (node.propertyName ?? node.name).text;
      const declaration = node.parent.parent.parent;
      if (name === "getBackendBaseURL" && !gatewayOriginUsers.has(path)) {
        record(node, "Use the generated gateway request contract");
      }
      if (
        name === "fetch" &&
        declaration.moduleSpecifier?.text.endsWith("/fetcher") &&
        path !== "core/api/gateway-request.ts" &&
        path !== "core/api/gateway-relative.ts" &&
        path !== "core/artifacts/loader.ts"
      ) {
        record(node, "Import gatewayFetch instead of the raw fetcher");
      }
    }
    if (
      ts.isVariableDeclaration(node) &&
      node.initializer &&
      (/^(?:(?:globalThis|window|self)\.)?fetch$/.test(
        node.initializer.getText(tree),
      ) ||
        (ts.isObjectBindingPattern(node.name) &&
          /^(?:globalThis|window|self)$/.test(node.initializer.getText(tree)) &&
          node.name.elements.some(
            (item) =>
              (item.propertyName ?? item.name).getText(tree) === "fetch",
          )))
    ) {
      record(node, "Use the generated gateway request contract");
    }
    if (ts.isCallExpression(node)) {
      const callee = node.expression;
      const fetchCall =
        (ts.isIdentifier(callee) && callee.text === "fetch") ||
        (ts.isPropertyAccessExpression(callee) &&
          callee.name.text === "fetch" &&
          ["globalThis", "window", "self"].includes(
            callee.expression.getText(tree),
          )) ||
        (ts.isElementAccessExpression(callee) &&
          ts.isStringLiteral(callee.argumentExpression) &&
          callee.argumentExpression.text === "fetch");
      if (fetchCall) {
        const firstArgument = node.arguments[0]
          ?.getText(tree)
          .replace(/\s+/g, "")
          .replace(/,(?=\))/g, "");
        if (!directFetch.get(path)?.has(firstArgument)) {
          record(node, "Use the generated gateway request contract");
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return findings;
}

if (
  process.argv[1] &&
  realpathSync(fileURLToPath(import.meta.url)) === realpathSync(process.argv[1])
) {
  const failures = walk(new URL("../src/", import.meta.url));
  if (failures.length) {
    console.error(failures.join("\n"));
    process.exitCode = 1;
  }
}
