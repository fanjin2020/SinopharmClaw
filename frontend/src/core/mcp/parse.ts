import type { MCPServerConfig } from "./types";

export type MCPServerDefinitionErrorCode =
  | "emptyDefinition"
  | "invalidJson"
  | "rootNotObject"
  | "emptyServerMap"
  | "serverConfigNotObject";

/** 粘贴定义，不能使用 `mcpServers` 地图。 */
export class MCPServerDefinitionError extends Error {
  readonly code: MCPServerDefinitionErrorCode;
  readonly serverName?: string;

  constructor(code: MCPServerDefinitionErrorCode, serverName?: string) {
    super(code);
    this.name = "MCPServerDefinitionError";
    this.code = code;
    this.serverName = serverName;
  }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isWrappedServerMap(value: Record<string, unknown>): value is Record<
  string,
  unknown
> & {
  mcpServers: Record<string, unknown>;
} {
  if (!Object.hasOwn(value, "mcpServers") || !isPlainObject(value.mcpServers)) {
    return false;
  }
  const candidates = Object.values(value.mcpServers);
  return candidates.length === 0 || candidates.every(isPlainObject);
}

/** 将一个已有的服务器序列化， 并输入解析器接受的相同复制- 粘贴格式。 */
export function formatMCPServerDefinition(
  name: string,
  config: MCPServerConfig,
): string {
  return JSON.stringify({ mcpServers: { [name]: config } }, null, 2);
}

/**
 * 解析 JSON 块 a MCP 服务器自行发布 README.
 *
 * 包式 `{"mcpServers": {...}}`,什么服务器文
 * 档和什么 `extensions_config.json` 存储以及
 * 一个赤名到相像的地图都被接受，所以复制的片段不管用哪种方式都有效。
 *
 * 这里只检查合并到配置图中所需的形状。 传
 * 输，命令允许列表， 和参数筛选由网关执行，
 * 这是无论客户端如何都必须持有的边界。
 */
export function parseMCPServerDefinition(
  input: string,
): Record<string, MCPServerConfig> {
  const trimmed = input.trim();
  if (!trimmed) {
    throw new MCPServerDefinitionError("emptyDefinition");
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    throw new MCPServerDefinitionError("invalidJson");
  }

  if (!isPlainObject(parsed)) {
    throw new MCPServerDefinitionError("rootNotObject");
  }

  // 允许将一个空服务器命名 `mcpServers`。 只有在该
  // 密钥的值本身看起来像一个名到名的映射时， 才将该密钥当作包件。
  const servers = isWrappedServerMap(parsed) ? parsed.mcpServers : parsed;

  const entries = Object.entries(servers);
  if (entries.length === 0) {
    throw new MCPServerDefinitionError("emptyServerMap");
  }

  return Object.fromEntries(
    entries.map(([name, config]) => {
      if (!isPlainObject(config)) {
        throw new MCPServerDefinitionError("serverConfigNotObject", name);
      }
      // 服务器启用在添加上: 刚粘贴的操作员定义是他们想要运
      // 行的定义， 而一个默默地降落的禁用项读作失败的添加。
      // 片段中的一个明文 `enabled` 仍然获胜。
      return [
        name,
        {
          enabled: true,
          description: "",
          ...config,
        } as MCPServerConfig,
      ] as const;
    }),
  );
}
