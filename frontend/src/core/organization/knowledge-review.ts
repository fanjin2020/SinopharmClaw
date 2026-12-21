import type {
  BusinessField,
  BusinessMetric,
  FieldDecision,
  Knowledge,
  Suggestions,
} from "./applications";

export const REVIEW_PAGE_SIZE = 24;
export const MAX_METRICS = 256;

export function displayName(key: string, label?: string) {
  return label && label !== key ? label + " · " + key : key;
}

export function hasMeaning(hint?: Suggestions["fields"][string]) {
  return !!hint?.label.trim() && hint.evidence !== "仅有类型，需补充含义";
}

export function decision(draft: Knowledge, table: string, key: string) {
  return draft.workspace?.decisions[table]?.[key];
}

type FieldEdit = {
  key: string;
  values: Partial<BusinessField>;
  mark?: FieldDecision | null;
};

// 字典、智能学习和批量操作共用一个草稿。只有管理员明确勾选字段时才联动启用表。
export function editFields(
  draft: Knowledge,
  table: string,
  edits: FieldEdit[],
): Knowledge {
  const current = draft.tables[table];
  if (!current || !edits.length) return draft;
  const fields = { ...current.fields };
  const decisions = { ...draft.workspace?.decisions };
  const marks = { ...decisions[table] };
  let enabled = current.enabled;
  for (const { key, values, mark } of edits) {
    const prior = fields[key];
    if (!prior) continue;
    if (mark === null) delete marks[key];
    else if (mark) marks[key] = mark;
    fields[key] = { ...prior, ...values };
    if (marks[key] === "ignored") fields[key].enabled = false;
    else if (values.enabled === true) enabled = true;
  }
  decisions[table] = marks;
  return {
    ...draft,
    workspace: { table, decisions },
    tables: { ...draft.tables, [table]: { ...current, enabled, fields } },
  };
}

export function adoptFields(
  draft: Knowledge,
  table: string,
  keys: string[],
  suggestions: Suggestions,
  origin: "model" | "local",
) {
  const edits: FieldEdit[] = [];
  for (const key of keys) {
    const hint = suggestions.fields[key];
    const old = draft.tables[table]?.fields[key];
    if (
      !hint ||
      !hasMeaning(hint) ||
      !old ||
      decision(draft, table, key) === "ignored"
    )
      continue;
    const sensitive = old.sensitive === true || hint.sensitive === true;
    edits.push({
      key,
      mark: origin,
      values: {
        label: hint.label,
        aliases: hint.aliases?.trim() ? hint.aliases.trim() : old.aliases,
        definition: hint.definition?.trim()
          ? hint.definition.trim()
          : old.definition,
        sensitive,
        minimum: sensitive ? Math.max(2, old.minimum ?? 5) : old.minimum,
      },
    });
  }
  return editFields(draft, table, edits);
}

export function metricColumns(metric: BusinessMetric) {
  return [
    metric.field,
    metric.time_key,
    ...(metric.filters ?? []).map((filter) => filter.field),
  ].filter((x): x is string => !!x);
}

export function missingColumns(draft: Knowledge, metric: BusinessMetric) {
  if (metric.formula) return [];
  const table = draft.tables[metric.table ?? ""];
  return metricColumns(metric).filter(
    (key) => !table?.enabled || !table.fields[key]?.enabled,
  );
}

export function removeMetric(draft: Knowledge, name: string) {
  return {
    ...draft,
    metrics: (draft.metrics ?? []).filter((m) => m.name !== name),
  };
}

// 前端只做定位和提示，发布时服务端按真实结构和当前权限重新校验。
export function publishBlocker(
  draft: Knowledge,
  api: boolean,
):
  | {
      step: "fields" | "relations" | "metrics";
      message: string;
      table?: string;
    }
  | undefined {
  const active = Object.entries(draft.tables).filter(([, t]) => t.enabled);
  if (!active.some(([, t]) => Object.values(t.fields).some((f) => f.enabled)))
    return {
      step: "fields",
      message:
        "请在字段字典勾选至少一个业务字段，并保持所属表启用。采纳建议仅修改含义。",
    };
  for (const [name, t] of active) {
    if (!t.label.trim())
      return {
        step: "fields",
        table: name,
        message: "请在字段字典填写 " + name + " 的业务名称。",
      };
    const empty = Object.keys(t.fields).find(
      (key) => t.fields[key]?.enabled && !t.fields[key]?.label.trim(),
    );
    if (empty)
      return {
        step: "fields",
        table: name,
        message: "请在字段字典补充 " + name + "." + empty + " 的业务含义。",
      };
    if (
      !t.company_key &&
      !draft.relations.some((r) => r.enabled && r.left === name)
    )
      return {
        step: "relations",
        table: name,
        message:
          name +
          " 缺少公司过滤字段，请在字段字典选择，或在表关联关系中确认公司路径。",
      };
  }
  if (api && !draft.metrics?.length)
    return {
      step: "metrics",
      message: "接口需要至少一个指标，请在指标中心添加。",
    };
  for (const metric of draft.metrics ?? []) {
    const missing = missingColumns(draft, metric);
    if (missing.length)
      return {
        step: "metrics",
        table: metric.table,
        message:
          "指标「" +
          metric.name +
          "」引用未启用的字段 " +
          metric.table +
          "." +
          missing.join("、") +
          "。请在字段字典启用或在指标中心移除该指标。",
      };
    if (metric.formula) {
      for (const match of metric.formula.matchAll(/\[([^\]]+)\]/g)) {
        if (!draft.metrics?.some((m) => m.name === match[1]))
          return {
            step: "metrics",
            message:
              "指标「" +
              metric.name +
              "」引用的「" +
              match[1] +
              "」已移除，请在指标中心调整公式。",
          };
      }
    }
  }
}

export function publishIssue(draft: Knowledge, api: boolean) {
  return publishBlocker(draft, api)?.message ?? "";
}
