export type SourceKind = "database" | "web" | "api";
export interface Source {
  id: string;
  name: string;
  kind: SourceKind;
  revision: number;
  enabled: boolean;
  connection: string;
  keywords: string[];
  has_secret: boolean;
  has_draft: boolean;
  published: boolean;
  url?: string;
  host?: string;
  port?: number;
  db_schema?: string;
  tables?: string[];
  username?: string;
  database?: string;
  path?: string;
  company_field?: string;
  value_field?: string;
  group_field?: string;
  total_field?: string;
}
export interface Application {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  keywords: string[];
  user_ids: string[];
  company_ids: string[];
  agents: Record<string, boolean>;
  selections?: Record<string, { user_ids: string[]; company_ids: string[] }>;
  revision: number;
  sources: Source[];
}
export interface ManagedAgent {
  id: string;
  display_name: string;
  owner: string;
}
export interface BusinessField {
  definition?: string;
  owner?: string;
  unit?: string;
  grain?: string;
  example?: string;
  time_key?: string;
  minimum?: number;
  sensitive?: boolean;
  calculation?: string;
  type: string;
  label: string;
  enabled: boolean;
  aliases: string;
  numeric: boolean;
  unique: boolean;
}
export interface BusinessTable {
  label: string;
  enabled: boolean;
  mode: "code" | "id";
  company_key: string;
  fields: Record<string, BusinessField>;
}
export interface Relation {
  left: string;
  column: string;
  right: string;
  target: string;
  enabled: boolean;
}
export interface Knowledge {
  revision: number;
  scanned_at: string;
  tables: Record<string, BusinessTable>;
  relations: Relation[];
}
export interface EditorProps {
  app: Application;
  refresh: () => Promise<void>;
}
export const kinds = {
  database: "数据库连接",
  web: "网页连接",
  api: "API 接口",
} as const;
export const splitWords = (value: string) =>
  Array.from(
    new Set(
      value
        .split(/[，,；;、\n]/)
        .map((x) => x.trim())
        .filter(Boolean),
    ),
  );
export const sourcePath = (aid: string, sid: string) =>
  "applications/" + aid + "/sources/" + sid;
