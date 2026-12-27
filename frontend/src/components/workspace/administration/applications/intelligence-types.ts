export interface InputMetric {
  label: string;
  app_id: string;
  source_id: string;
  metric: string;
}

export interface Rule {
  name: string;
  aliases: string;
  unit: string;
  roles: string[];
  formula: string;
  parts: InputMetric[];
  department_alignment?: DepartmentAlignment;
}
export interface DepartmentAlignment {
  company_id: string;
  start: number;
  end: number;
}
export interface Catalog {
  sources: {
    app_id: string;
    app: string;
    source_id: string;
    name: string;
    metrics: { name: string; unit: string }[];
  }[];
  roles: { id: string; name: string }[];
  proposals?: { id: string; parts: InputMetric[]; stale: boolean }[];
  rules: {
    id: string;
    revision: number;
    draft: Rule;
    active: boolean;
    changed: boolean;
    stale: boolean;
  }[];
}
export interface Quality {
  feedback?: Partial<Record<"wrong" | "suggest" | "good", number>>;
  stats: { kind: string; count: number; ms: number; hint: string }[];
  pending: {
    id: string;
    created_at: string;
    metric: string;
    suggestion: string;
    rating?: string;
    reason?: string;
    owner?: string;
    frequency?: number;
    outcome: string;
  }[];
  terms: {
    id: string;
    alias: string;
    metric: string;
    source_id: string;
    active: boolean;
  }[];
  cases: {
    id: string;
    question: string;
    expected: string;
    tolerance: string;
    last_result?: {
      passed: boolean;
      at: string;
      outcome: string;
      stale?: boolean;
    };
  }[];
}
export interface DeskProps {
  catalog: Catalog;
  run: (
    ...args:
      | [
          path:
            | ""
            | "joint"
            | `joint/${string}/${string}`
            | `joint/proposals/${string}/draft`
            | "quality/cases"
            | `quality/cases/${string}/${string}`
            | `quality/review/${string}`
            | `quality/terms/${string}/remove`,
          method: "POST",
          body?: unknown,
        ]
      | [path: `joint/${string}`, method: "PUT", body?: unknown]
  ) => Promise<boolean>;
  busy: boolean;
}
export const selectStyle =
  "bg-background h-9 w-full min-w-0 rounded-md border px-2 text-sm";
