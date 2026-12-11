/**
 * 在共享取取器开始登录重定向401后提升。
 *
 * 呼叫者可能使用此类型来避免显示第二个，误导性
 * API 的错误，而浏览器已经在导航到认证流。
 */
export class UnauthorizedError extends Error {
  constructor() {
    super("Unauthorized");
    this.name = "UnauthorizedError";
  }
}

/**
 * A失败网关 REST 响应。
 *
 * `message` 保留了历史意义(一串 `detail`,一说 `detail.message`,
 * 一说是呼叫者回退),因此，只读 `error.message` 的
 * 呼叫者不变。 coded mistake `detail: { code, message, params }`
 * 也曝光了 `code` 和 `params`,用于本
 * 地化 UI 的复制。 `rawMessage` 是服务器自己为"细节"而发的文本。
 * disclosure.
 */
export class GatewayApiError extends Error {
  readonly status: number;
  /** `detail.code` 对于一个被编码的错误， `"invalid_request"` 对于 FastAPI 的列表细节， 否则 null. */
  readonly code: string | null;
  readonly params: Record<string, unknown>;
  /** 服务器的讯息(字符串细节， `detail.message`,或列表的 `msg` s); ""当时没有。 */
  readonly rawMessage: string;

  constructor({
    message,
    status,
    code,
    params,
    rawMessage,
  }: {
    message: string;
    status: number;
    code: string | null;
    params: Record<string, unknown>;
    rawMessage: string;
  }) {
    super(message);
    this.name = "GatewayApiError";
    this.status = status;
    this.code = code;
    this.params = params;
    this.rawMessage = rawMessage;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 解释 a FastAPI 出错体 `{ detail }` 不掷出。 */
export function parseGatewayApiError(
  body: unknown,
  status: number,
  fallback: string,
): GatewayApiError {
  const detail = isRecord(body) ? body.detail : undefined;
  if (typeof detail === "string") {
    return new GatewayApiError({
      message: detail,
      status,
      code: null,
      params: {},
      rawMessage: detail,
    });
  }
  if (isRecord(detail)) {
    const rawMessage = typeof detail.message === "string" ? detail.message : "";
    return new GatewayApiError({
      message: rawMessage || fallback,
      status,
      code: typeof detail.code === "string" && detail.code ? detail.code : null,
      params: isRecord(detail.params) ? detail.params : {},
      rawMessage,
    });
  }
  if (Array.isArray(detail)) {
    // FastAPI 自有的验证机构:畸形 JSON 或误作场型。
    const rawMessage = detail
      .map((item) =>
        isRecord(item) && typeof item.msg === "string" ? item.msg : "",
      )
      .filter(Boolean)
      .join("; ");
    return new GatewayApiError({
      message: fallback,
      status,
      code: "invalid_request",
      params: {},
      rawMessage,
    });
  }
  return new GatewayApiError({
    message: fallback,
    status,
    code: null,
    params: {},
    rawMessage: "",
  });
}

/**
 * 投出一个失败的网关 REST 响应 GatewayApiError.
 *
 * 解析 FastAPI 错误信封 `{ detail: string }`,
 * 编码 `{ detail: { code, message, params } }`,
 * 或 FastAPI 验证表等，
 * 并回落到机身缺失或无消息时的呼叫人提供的消息。 共享域名 API
 * 模块(通道，预定任务),所以信封格式完全在一个地方被解释。
 */
export async function throwGatewayApiError(
  response: Response,
  fallback: string,
): Promise<never> {
  const body: unknown = await response.json().catch(() => ({}));
  throw parseGatewayApiError(body, response.status, fallback);
}
