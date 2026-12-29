import type {
  Asset,
  Blueprint,
  InterviewCandidate,
  InterviewField,
  InterviewResponse,
  Trial,
} from "./api";

export const interviewFields = [
  "title",
  "purpose",
  "steps",
  "rules",
  "questions",
] as const;
export type Change = InterviewField | "comparison";
export const labels: Record<Change, string> = {
  title: "技能名称",
  purpose: "业务任务",
  steps: "指标与图表",
  rules: "报告规则",
  questions: "调度问法",
  comparison: "试跑对比",
};

export type AuthoringState = {
  body: Blueprint;
  comparison: NonNullable<Trial["comparison"]>;
  manual: InterviewField[];
  conflicts: InterviewField[];
};

export function available(assets: Asset[], id: string, version: number) {
  return assets.find(
    (a) =>
      a.id === id && a.version === version && a.enabled !== false && !a.stale,
  );
}

// 目录刷新或选择失效后，即使同名版本仍可用，也不能沿用原来的建议。
export function canUseProposal(
  reply: InterviewResponse,
  assets: Asset[],
  prior: Blueprint,
  selections: InterviewCandidate[],
) {
  const steps = reply.proposal?.steps ?? prior.steps;
  return (
    selections.every(({ id, version }) =>
      steps.some((s) => s.asset_id === id && s.version === version),
    ) &&
    steps.every((s) => {
      const asset = available(assets, s.asset_id, s.version);
      return (
        asset &&
        (!s.group || asset.groups.includes(s.group)) &&
        !prior.steps.some(
          (old) => old.asset_id === s.asset_id && old.version !== s.version,
        )
      );
    })
  );
}

export function changedFields(
  reply: InterviewResponse,
  value: AuthoringState,
  scope: "draft" | "trial",
): Change[] {
  const proposal = reply.proposal;
  // 兼容未返回字段列表的旧接口。制度与回归预期永远只由作者手动维护。
  const fields: Change[] =
    scope === "draft" && proposal
      ? interviewFields.filter(
          (key) =>
            (reply.changed_fields?.includes(key) ?? true) &&
            proposal[key] !== undefined &&
            JSON.stringify(value.body[key]) !== JSON.stringify(proposal[key]),
        )
      : [];
  if (reply.comparison != null && reply.comparison !== value.comparison)
    fields.push("comparison");
  return fields;
}

export function initiallySelected(
  key: Change,
  value: AuthoringState,
  proposal?: Blueprint,
) {
  if (key === "comparison") return true;
  if (key !== "steps") return !value.manual.includes(key);
  // 追加指标可直接勾选。删减、改写手选步骤需作者明确选择。
  return value.body.steps.every((step) =>
    proposal?.steps.some(
      (next) =>
        next.asset_id === step.asset_id &&
        next.version === step.version &&
        (!value.manual.includes("steps") ||
          (Object.keys(step) as (keyof typeof step)[]).every(
            (k) => step[k] === next[k],
          )),
    ),
  );
}

// 从同一份原稿重放仍选中的字段。撤销单项不会连带恢复已撤掉的其它字段。
export function applyFields(
  original: AuthoringState,
  reply: InterviewResponse,
  accepted: Change[],
): AuthoringState {
  if (!accepted.length) return original;
  const edits = interviewFields.filter((key) => accepted.includes(key));
  let body = original.body;
  if (edits.length && reply.proposal) {
    body = { ...body };
    for (const key of edits)
      Object.assign(body, { [key]: reply.proposal[key] });
  }
  const conflicts = new Set(
    original.conflicts.filter((key) => !edits.includes(key)),
  );
  if (edits.length) {
    for (const key of reply.conflict_fields ?? []) conflicts.add(key);
  }
  return {
    ...original,
    body,
    conflicts: [...conflicts],
    comparison: accepted.includes("comparison")
      ? (reply.comparison ?? original.comparison)
      : original.comparison,
  };
}
