export interface MCPServerConfig extends Record<string, unknown> {
  enabled: boolean;
  description: string;
  /** 仅显示元数据。从未被传递到 MCP 运输。 */
  presentation?: Record<string, unknown>;
}

export interface MCPConfig {
  mcp_servers: Record<string, MCPServerConfig>;
}
