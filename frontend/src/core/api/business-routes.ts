import type { GatewayMethod } from "./gateway-path";
import type { GatewayApiPath } from "./openapi-contract";

// 业务路径和可用方法都从网关契约推导，查询串不参与路由匹配。
type Expand<Path extends string> =
  Path extends `${infer Before}{${string}}${infer After}`
    ? `${Before}${string}${Expand<After>}`
    : Path;
type Paths<Base extends string, Method extends string> = Method extends string
  ? {
      [Key in Extract<
        GatewayApiPath,
        `${Base}${string}`
      >]: Method extends GatewayMethod<Key>
        ? Key extends `${Base}${infer Rest}`
          ? Expand<Rest>
          : never
        : never;
    }[Extract<GatewayApiPath, `${Base}${string}`>]
  : never;
type Query<P extends string> = P | `${P}?${string}`;
export type AdminPath<M extends string> = Query<Paths<"/api/v1/admin/", M>>;
export type StudioPath<M extends string> = Query<
  Paths<"/api/v1/skill-studio", M>
>;
export type DispatchPath<M extends string> = Paths<
  "/api/v1/admin/dispatch/",
  M
>;
type Mutation = "POST" | "PUT" | "PATCH" | "DELETE";
export type AdminCall =
  | [
      path: AdminPath<"GET">,
      method?: "GET",
      body?: undefined,
      signal?: AbortSignal,
    ]
  | {
      [M in Mutation]: [
        path: AdminPath<M>,
        method: M,
        body?: unknown,
        signal?: AbortSignal,
      ];
    }[Mutation];
export type StudioCall =
  | [path: StudioPath<"GET">, body?: undefined, signal?: AbortSignal]
  | [
      path: StudioPath<"POST">,
      body: NonNullable<unknown>,
      signal?: AbortSignal,
    ];

type StripAdmin<P extends string> = P extends `/api/v1/admin/${infer Rest}`
  ? Rest
  : never;
export type SourcePath = Expand<
  Extract<StripAdmin<GatewayApiPath>, `applications/${string}/sources/{sid}`>
>;
