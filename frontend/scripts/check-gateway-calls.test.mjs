import assert from "node:assert/strict";
import test from "node:test";

import { inspect } from "./check-gateway-calls.mjs";

test("识别全局 fetch 和导入别名绕过", () => {
  const source = [
    'import { fetch as rawRequest } from "@/core/api/fetcher";',
    'import { getBackendBaseURL as origin } from "@/core/config";',
    'rawRequest(origin() + "/api/agents");',
    'globalThis.fetch("/api/agents");',
    'window["fetch"]("/api/agents");',
    "const indirect = window.fetch;",
    "const { fetch: anotherAlias } = globalThis;",
  ].join("\n");
  assert.deepEqual(
    inspect("core/new-api.ts", source).map((finding) => finding.split(":")[1]),
    ["1", "2", "4", "5", "6", "7"],
  );
});

test("接受类型化请求，且静态资源例外仅适用于既有调用", () => {
  assert.deepEqual(
    inspect("core/new-api.ts", 'gatewayFetch("/api/agents", undefined);'),
    [],
  );
  assert.deepEqual(
    inspect("components/landing/star-counter.tsx", 'fetch("/github-stars");'),
    [],
  );
  assert.equal(
    inspect("components/landing/star-counter.tsx", 'fetch("/api/agents");')
      .length,
    1,
  );
});

test("管理后台和技能工坊按契约检查方法、参数、拼写与别名", () => {
  const path = "components/workspace/skill-studio/page.tsx";
  const source = [
    'import {directoryApi as request} from "@/core/organization/directory";',
    'request("missing-role-api","GET");',
    'directoryApi("directory/roles","DELETE");',
    'directoryApi("directory/roles/","DELETE");',
    'directoryApi("directory/roles/{key}","DELETE");',
    'directoryApi("applications/a/sources/abc/learn","GET");',
    'api("/app/drafts");',
    'gatewayFetchRelative("/api/v1/admin/users/123",{method:"GET"});',
    'api("/app/drafts", { name:"case" });',
    'directoryApi("directory/roles/123","DELETE");',
    'directoryApi("applications/a/sources/abc/learn?revision=2","POST");',
    'directoryApi("directory/roles?offset=0");',
  ].join("\n");
  assert.deepEqual(
    inspect(path, source).map((x) => x.split(":")[1]),
    ["2", "3", "4", "5", "6", "7", "8"],
  );
});
