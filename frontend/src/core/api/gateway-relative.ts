import { getBackendBaseURL } from "@/core/config";

import { fetch } from "./fetcher";
import { gatewaySegment, isGatewayCatchall } from "./gateway-path";
import { GATEWAY_OPENAPI_PATHS } from "./openapi-contract";

// 两个删除接口允许清理历史空名称。其他参数仍要求非空。
const legacyNames = new Set<keyof typeof GATEWAY_OPENAPI_PATHS>([
  "/api/mcp/config/servers/{server_name}",
  "/api/mcp/personal/config/servers/{server_name}",
]);

const routes = Object.entries(GATEWAY_OPENAPI_PATHS)
  .map(([path, spec]) => {
    const parts = path.split(/\{([^{}]+)\}/);
    const expression = parts
      .map((part, index) =>
        index % 2 === 0
          ? part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
          : part === "server_name" &&
              spec.methods.length === 1 &&
              spec.methods[0] === "DELETE" &&
              legacyNames.has(path as keyof typeof GATEWAY_OPENAPI_PATHS)
            ? "[^/]*"
            : isGatewayCatchall(path, part)
              ? ".+"
              : "[^/]+",
      )
      .join("");
    return {
      pattern: new RegExp(`^${expression}$`),
      methods: new Set<string>(spec.methods),
      specificity: parts.reduce(
        (size, part, i) => size + (i % 2 === 0 ? part.length : 0),
        0,
      ),
    };
  })
  .sort((first, second) => second.specificity - first.specificity);

class UnknownGatewayOperation extends TypeError {
  constructor(
    method: string,
    path: string,
    readonly allowedMethods?: ReadonlySet<string>,
  ) {
    super(`Unknown gateway operation: ${method} ${path}`);
  }
}

// 共享业务客户端仍可接收旧的相对地址。发送前根据生成契约检查路由和方法，
// 并逐段规范化原来已编码或未编码的路径变量。查询参数按原样透传。
function checkedRelativePath(uri: string, method: string): string {
  const index = uri.indexOf("?");
  const path = index < 0 ? uri : uri.slice(0, index);
  const query = index < 0 ? "" : uri.slice(index);
  const route = routes.find(({ pattern }) => pattern.test(path));
  if (!route?.methods.has(method)) {
    throw new UnknownGatewayOperation(method, path, route?.methods);
  }
  const normalized = path
    .split("/")
    .map((segment) => gatewaySegment(decodeURIComponent(segment)))
    .join("/");
  return normalized + query;
}

export async function gatewayFetchRelative(
  uri: string,
  init?: RequestInit,
): Promise<Response> {
  const url =
    getBackendBaseURL() +
    checkedRelativePath(uri, init?.method?.toUpperCase() ?? "GET");
  return init === undefined ? fetch(url) : fetch(url, init);
}

// Next.js 的内存代理需要保留传入的头部、HTTP 方法及上游来源。
export async function gatewayProxyFetch(
  base: string,
  path: string,
  init: RequestInit,
): Promise<Response> {
  let relativePath: string;
  try {
    relativePath = checkedRelativePath(
      path,
      init.method?.toUpperCase() ?? "GET",
    );
  } catch (error) {
    if (!(error instanceof UnknownGatewayOperation)) throw error;
    if (!error.allowedMethods) {
      return Response.json({ detail: "Not Found" }, { status: 404 });
    }
    return Response.json(
      { detail: "Method Not Allowed" },
      { status: 405, headers: { Allow: [...error.allowedMethods].join(", ") } },
    );
  }
  const url = new URL(relativePath, base);
  return globalThis.fetch(url, init);
}
