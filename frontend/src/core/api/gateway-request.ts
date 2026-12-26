import { fetch } from "./fetcher";
import {
  type GatewayMethod,
  type GatewayPathArgs,
  gatewayPath,
  gatewayUrl,
} from "./gateway-path";
import type { GatewayApiPath } from "./openapi-contract";

export type GatewayRequestInit<Path extends GatewayApiPath> =
  "GET" extends GatewayMethod<Path>
    ?
        | (Omit<RequestInit, "method"> & { method?: GatewayMethod<Path> })
        | undefined
    : Omit<RequestInit, "method"> & { method: GatewayMethod<Path> };

export function gatewayFetch<Path extends GatewayApiPath>(
  path: Path,
  init: GatewayRequestInit<NoInfer<Path>>,
  ...args: GatewayPathArgs<NoInfer<Path>>
): Promise<Response> {
  const url = gatewayUrl<Path>(path, ...args);
  return init === undefined ? fetch(url) : fetch(url, init);
}

// 账户表单与登录页面共用浏览器来源上的凭据。
export function gatewaySameOriginFetch<Path extends GatewayApiPath>(
  path: Path,
  init: GatewayRequestInit<NoInfer<Path>>,
  ...args: GatewayPathArgs<NoInfer<Path>>
): Promise<Response> {
  const url = gatewayPath<Path>(path, ...args);
  return fetch(url, init);
}

// 登录和服务端鉴权各自处理 401，并选择自己的网关来源。
export function gatewayRawFetch<Path extends GatewayApiPath>(
  base: string,
  path: Path,
  init: GatewayRequestInit<NoInfer<Path>>,
  ...args: GatewayPathArgs<NoInfer<Path>>
): Promise<Response> {
  const url = base + gatewayPath<Path>(path, ...args);
  return init === undefined
    ? globalThis.fetch(url)
    : globalThis.fetch(url, init);
}
