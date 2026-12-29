import type { StudioCall, StudioPath } from "@/core/api/business-routes";
import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";
import { reportFilename } from "@/core/threads/report-delivery";

async function send(
  path: StudioPath<"GET" | "POST">,
  body?: unknown,
  signal?: AbortSignal,
  timeoutMs = 30_000,
) {
  const deadline = AbortSignal.timeout(timeoutMs);
  const requestSignal = signal ? AbortSignal.any([signal, deadline]) : deadline;
  const result = await gatewayFetchRelative("/api/v1/skill-studio" + path, {
    method: body === undefined ? "GET" : "POST",
    cache: "no-store",
    signal: requestSignal,
    ...(body === undefined
      ? {}
      : {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
  });
  if (!result.ok)
    await throwGatewayApiError(result, "操作失败，请检查授权、版本和数据源。");
  return result;
}
export async function api<T>(...[path, body, signal]: StudioCall): Promise<T> {
  return (await send(path, body, signal)).json() as Promise<T>;
}

export async function download(
  path:
    | `/${string}/published/${string}/${string}`
    | `/${string}/drafts/${string}/${string}`,
  trial: Trial,
  proof: string,
  format: string,
  signal?: AbortSignal,
) {
  // 导出只提交查询条件与回执，服务端复查当前账号，不接收页面拼装的正文。
  const file = await send(
    `${path}/download`,
    { trial, proof, format },
    signal,
    90_000,
  );
  const blob = await file.blob();
  signal?.throwIfAborted();
  if (!blob.size) throw new Error("报告文件为空，请重新生成。");
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = reportFilename(
    file.headers.get("Content-Disposition"),
    "业务报告-" + trial.month + "." + format,
    format,
  );
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

export type Entry = { id: string; name: string };
export type Ref = {
  condition?: {
    clause: string;
    asset_id: string;
    op: "gt" | "ge" | "lt" | "le";
    threshold: string;
    unit: string;
  };
  dataset: string;
  document: string;
  edition: string;
  valid_from: string;
  valid_until: string;
  companies: string[];
};
export type Asset = Entry & {
  version: number;
  meaning: string;
  unit: string;
  groups: string[];
  enabled: boolean;
  allow_export: boolean;
  person_key?: string;
  minimum_people: number;
  require_balance?: boolean;
  stale?: boolean;
  source_id?: string;
  metric?: string;
  joint_id?: string;
  closed_through?: string;
};
export type Step = {
  asset_id: string;
  version: number;
  group: string;
  chart: "bar" | "pie" | "table" | "trend" | "diverging" | "stacked" | "dual";
  ranking?: "" | "top" | "bottom";
  distribution?: boolean;
  diagnostics?: boolean;
  limit?: number;
  factor_asset?: string | null;
  method?: "midpoint" | "lmdi";
};
export type Case = {
  month: string;
  expected: "available" | "pending" | "empty" | "mixed";
  states?: {
    asset_id: string;
    group_key: string;
    state: "value" | "pending" | "unavailable" | "undefined";
  }[];
};
export type Blueprint = {
  title: string;
  purpose: string;
  steps: Step[];
  rules: string[];
  questions: string[];
  cases: Case[];
  references: Ref[];
};
export type Draft = { id: string; revision: number; body: Blueprint };
export type BlueprintDifference = {
  [K in keyof Blueprint]: {
    field: K;
    before: Blueprint[K] | null;
    after: Blueprint[K];
  };
}[keyof Blueprint];
export type Version = Draft & {
  diff: BlueprintDifference[];
};
export type Trial = {
  end_month?: string;
  comparison?: "" | "同比" | "环比";
  mode: "live" | "synthetic";
  month: string;
  companies: string[];
  perspective: string;
};
export type InterviewField = Exclude<keyof Blueprint, "cases" | "references">;
export type InterviewCandidate = Pick<
  Asset,
  "id" | "version" | "name" | "meaning" | "unit"
> & {
  groups?: string[];
  closed_through?: string | null;
};
export type InterviewResponse = {
  message: string;
  source?: "local" | "model";
  reason?: string | null;
  retryable?: boolean;
  can_request_metric?: boolean;
  revision?: number;
  scope?: "draft" | "trial";
  checks?: string[];
  unmet?: string[];
  conflicts?: string[];
  conflict_fields?: InterviewField[];
  changed_fields?: (InterviewField | "comparison")[];
  proposal?: Blueprint;
  comparison?: NonNullable<Trial["comparison"]> | null;
  candidates?: InterviewCandidate[];
};
export type Cell = {
  id: string;
  label: string;
  asset_id: string;
  version: number;
  unit: string;
  period: string;
  dimension: string;
  group: string;
  value: string | null;
  state: string;
  diagnostic_note?: string;
  pending_reason?: string;
  evidence?: string[];
  method?: string;
  threshold?: string;
  median?: string;
  mad?: string;
  sample_size?: number;
  net?: string;
};
export type ChartSpec = {
  kind: string;
  title: string;
  unit: string;
  labels: string[];
  offsets?: string[];
  series: { name: string; ids: string[]; values: string[] }[];
};
export type Result = {
  revision?: number;
  title?: string;
  export_formats?: string[];
  charts?: ChartSpec[];
  status?: string;
  cells: Cell[];
  proof: string;
  mode: string;
  companies: string[];
  export_allowed: boolean;
  case_candidate?: Case;
  unverified_assets?: string[];
  checks?: {
    month: string;
    passed: boolean;
    actual: string;
    states_matched?: boolean;
    compared?: number;
    matched?: number;
    missing?: number;
  }[];
  citations: {
    clause?: string;
    review?: string[];
    title: string;
    page: number | null;
  }[];
};
export type Published = {
  id: string;
  app_id?: string;
  reference?: string;
  skill: string;
  title: string;
  purpose: string;
  agent_name: string;
  agent_id: string;
  revision: number;
  automatic: boolean;
  auto_ready?: boolean;
  charts: Step[];
};
// 审核快照经过脱敏，不可直接用于编辑或保存草稿。
export type ReviewSnapshot = {
  revision: number;
  body: Omit<Blueprint, "references" | "cases"> & {
    references: Pick<Ref, "edition">[];
    cases: Pick<Case, "month" | "expected">[];
  };
  asset_names?: string[];
  asset_details?: ({
    definition: string;
    unit: string;
    require_balance: boolean;
  } | null)[];
  automatic: boolean;
  live: boolean;
};
export type Review = ReviewSnapshot & {
  id: string;
  draft_id?: string;
  baseline?: ReviewSnapshot | null;
  content_restricted?: boolean;
  checks?: {
    month: string;
    passed: boolean;
    compared?: number;
    matched?: number;
    missing?: number;
    states_matched?: boolean;
    matched_assets?: string[];
  }[];
  author: string;
  target?: string;
  agent_id: string;
  own: boolean;
  separate_publisher_needed?: boolean;
  status: string;
  epoch: number;
  current_binding?: boolean;
  revoked?: boolean;
  everyone: boolean;
  changed: boolean;
  issue?: string;
  compared?: number;
  reason: string;
};
export type Workspace = {
  actions: string[];
  assets: Asset[];
  companies: { code: string; name: string }[];
  agents: (Entry & { everyone: boolean; auto: boolean })[];
  drafts: Draft[];
  published: Published[];
  reviews: Review[];
  review_meta?: { count: number };
  documents: Ref[];
  document_registry?: {
    id: string;
    reference: Ref;
    status: "active" | "archived" | "revoked";
  }[];
  events: {
    created_at: string;
    operation: string;
    target: string;
    outcome: string;
  }[];
};
export type Task = (work: () => Promise<void>) => Promise<void>;
export type Context = {
  root: `/${string}`;
  data: Workspace;
  busy: boolean;
  run: Task;
  reload: () => Promise<void>;
};
export type Choice = {
  meaning?: string;
  name: string;
  unit: string;
  source: string;
  source_id?: string;
  metric?: string;
  joint_id?: string;
};
export type RegistryData = {
  choices: Choice[];
  roles: (Entry & { actions: string[] })[];
  history: Asset[];
};
