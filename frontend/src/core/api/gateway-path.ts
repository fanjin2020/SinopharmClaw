import { getBackendBaseURL } from "@/core/config";

import {
  type GatewayApiPath,
  type GATEWAY_OPENAPI_PATHS,
} from "./openapi-contract";

export type GatewayMethod<Path extends GatewayApiPath> =
  (typeof GATEWAY_OPENAPI_PATHS)[Path]["methods"][number];

type ParameterNames<Path extends string> =
  Path extends `${string}{${infer Name}}${infer Rest}`
    ? Name | ParameterNames<Rest>
    : never;

export type GatewayPathArgs<Path extends GatewayApiPath> = [
  ParameterNames<Path>,
] extends [never]
  ? [params?: undefined, query?: string | URLSearchParams]
  : [
      params: Record<ParameterNames<Path>, string | number>,
      query?: string | URLSearchParams,
    ];

// 制品路由的 path 参数是后端明确定义的多段路径。其余参数均按单段编码。
const pathParameters = new Set<GatewayApiPath>([
  "/api/threads/{thread_id}/artifacts/{path}",
  "/api/plugins/{namespace}/assets/{revision}/{path}",
]);

export function isGatewayCatchall(path: string, name: string) {
  return name === "path" && (pathParameters as ReadonlySet<string>).has(path);
}

export function gatewaySegment(value: string) {
  if (value === "." || value === "..") {
    throw new TypeError("Gateway path parameter cannot be a dot segment");
  }
  return encodeURIComponent(value);
}

export function gatewayPath<Path extends GatewayApiPath>(
  path: Path,
  ...[params, query]: GatewayPathArgs<NoInfer<Path>>
): string {
  const values: Readonly<Record<string, string | number>> | undefined = params;
  const resolved = path.replace(/\{([^}]+)\}/g, (_, name: string) => {
    if (!values || !Object.hasOwn(values, name)) {
      throw new TypeError(`Missing gateway path parameter: ${name}`);
    }
    const value = String(values[name]);
    return isGatewayCatchall(path, name)
      ? value.split("/").map(gatewaySegment).join("/")
      : gatewaySegment(value);
  });
  const search = query?.toString();
  return search
    ? `${resolved}${search.startsWith("?") ? "" : "?"}${search}`
    : resolved;
}

export function gatewayUrl<Path extends GatewayApiPath>(
  path: Path,
  ...args: GatewayPathArgs<NoInfer<Path>>
): string {
  return getBackendBaseURL() + gatewayPath<Path>(path, ...args);
}
