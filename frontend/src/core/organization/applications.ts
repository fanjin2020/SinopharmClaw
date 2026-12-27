export type SourceKind = "database" | "web" | "api";
export interface DatabaseTarget {
  host: string;
  port: number;
  revision: number;
  active: boolean;
  enabled: boolean;
  blocked: boolean;
}
export interface SourceGovernance {
  closing_cache_enabled: boolean;
  shadow_regression_enabled: boolean;
  query_max_concurrency?: number | null;
  query_execution_ms?: number | null;
}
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
  governance?: SourceGovernance;
  url?: string;
  host?: string;
  port?: number;
  db_schema?: string;
  tables?: string[];
  last_check?: { ok: boolean; checked_at: string; message: string } | null;
  learned_at?: string | null;
  review?: {
    reference: string;
    last_success_at: string | null;
    remaining_seconds: number | null;
    failures: number;
    category: string | null;
    recovered_at: string | null;
    alerting: boolean;
  };
  saved_at?: string | null;
  learned_count?: number;
  selected_count?: number;
  username?: string;
  database?: string;
  path?: string;
  company_field?: string;
  value_field?: string;
  group_field?: string;
  record_keys?: string[];
  snapshot_field?: string;
  page_field?: string;
  total_field?: string;
  company_map?: Record<string, string>;
  api_labels?: Record<string, string>;
  method?: "GET" | "POST";
  readonly_post?: boolean;
  page_param?: string;
  size_param?: string;
  page_size?: number;
  client_id?: string;
  token_path?: string;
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
  fiscal_calendars?: { start_month: number; effective_month: number }[];
  sources: Source[];
  database_targets?: DatabaseTarget[];
}
export interface ManagedAgent {
  id: string;
  display_name: string;
  owner: string;
}
export interface GlossaryRef {
  term_id: string;
  version: number;
}
export interface GlossaryWarning {
  kind: "field" | "metric";
  table: string;
  name: string;
  reference: GlossaryRef;
  code: "stale" | "unverified" | "unit_display" | "conflict" | "wording_review";
  label: string;
  actual?: string;
  expected?: string;
  current_version?: number | null;
}
export interface BusinessField {
  glossary_ref?: GlossaryRef | null;
  glossary_rules?: Record<string, string> | null;
  definition?: string;
  owner?: string;
  unit?: string;
  grain?: string;
  example?: string;
  time_key?: string;
  minimum?: number;
  sensitive?: boolean;
  breakdown?: boolean;
  calculation?: string;
  type: string;
  label: string;
  enabled: boolean;
  aliases: string;
  numeric: boolean;
  unique: boolean;
}
export interface BusinessTable {
  dept_key?: string;
  dept_map?: Record<string, string>;
  keys?: Record<string, string>;
  composite_keys?: string[][];
  label: string;
  enabled: boolean;
  mode: "code" | "id";
  company_key: string;
  fields: Record<string, BusinessField>;
}
export interface Relation {
  route?: string;
  origin?: string;
  left: string;
  column: string;
  right: string;
  target: string;
  enabled: boolean;
}
export interface BusinessMetric {
  glossary_ref?: GlossaryRef | null;
  glossary_rules?: Record<string, string> | null;
  route?: string;
  name: string;
  aliases?: string;
  definition?: string;
  unit?: string;
  units?: { storage: string; display: string; precision: number } | null;
  aggregation?: {
    time: "禁止" | "可加" | "重算" | "期末" | "月均";
    organization: "禁止" | "可加" | "重算";
    organization_basis: string;
  } | null;
  table?: string;
  field?: string;
  time_key?: string;
  time_mode?: string;
  operation?: string;
  formula?: string;
  filters?: { field: string; op: string; value: string }[];
}
export interface Suggestions {
  warnings?: string[];
  label: string;
  fields: Record<
    string,
    {
      label: string;
      definition?: string;
      aliases?: string;
      sensitive?: boolean;
      category?: string;
      evidence: string;
    }
  >;
  metrics?: BusinessMetric[];
}
type BucketGrouping = {
  name: string;
  table: string;
  field: string;
  null_label: string;
  default_label: string;
};
export type DerivedDimension = BucketGrouping &
  (
    | {
        kind: "numeric";
        unit: string;
        buckets: {
          label: string;
          lower: string | null;
          upper: string | null;
        }[];
      }
    | { kind: "enum"; buckets: { label: string; values: string[] }[] }
  );
export type FieldDecision = "local" | "model" | "manual" | "ignored";
export interface LearningProgress {
  job: string;
  table: string;
  columns: string[];
  cores: string[];
  semantic: boolean;
  include_profile_hints: boolean;
  has_instruction: boolean;
  completed: number;
  total: number;
  suggested: number;
  missing: number;
  failed: number;
}
export interface Knowledge {
  learning_progress?: Record<string, LearningProgress>;
  glossary_warnings?: GlossaryWarning[];
  workspace?: {
    table: string;
    decisions: Record<string, Record<string, FieldDecision>>;
  };
  revision: number;
  scanned_at: string;
  changes?: Partial<Record<"added" | "removed" | "changed", string[]>>;
  tables: Record<string, BusinessTable>;
  relations: Relation[];
  insights?: { tables: Record<string, Suggestions>; relations: Relation[] };
  metrics?: BusinessMetric[];
  derived_dimensions?: DerivedDimension[];
  editions?: { version: number; at: string; metrics: BusinessMetric[] }[];
  saved_at?: string;
}
export const knowledgePayload = (draft: Knowledge) => ({
  revision: draft.revision,
  ...(draft.workspace ? { workspace: draft.workspace } : {}),
  tables: draft.tables,
  relations: draft.relations,
  metrics: draft.metrics ?? [],
  ...(draft.derived_dimensions
    ? { derived_dimensions: draft.derived_dimensions }
    : {}),
});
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
  `applications/${encodeURIComponent(aid)}/sources/${encodeURIComponent(sid)}` as const;
