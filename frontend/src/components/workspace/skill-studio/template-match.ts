import type { Asset, Step } from "./api";
import type { Template } from "./template-catalog";

export type Selection = {
  key: string;
  group: string;
  locked: boolean;
};
type Candidate = {
  asset: Asset;
  key: string;
  evidence: string;
  confirm: boolean;
};

export function emptySelection(): Selection {
  return { key: "", group: "", locked: false };
}

export function templateOptions(template: Template, assets: Asset[]) {
  return template.roles.map((role) =>
    assets.flatMap((asset): Candidate[] => {
      // 单位和分组只能排除不合适的候选，不能独立证明业务含义相符。
      if (
        !asset.enabled ||
        asset.stale ||
        (template.requiredGroup &&
          !asset.groups.includes(template.requiredGroup)) ||
        (role.units && !role.units.includes(asset.unit.trim())) ||
        role.excludeUnits?.includes(asset.unit.trim()) ||
        role.exclude?.some((word) => asset.name.includes(word))
      )
        return [];

      const term = role.concepts.find((word) => asset.name.includes(word));
      const concept =
        term ?? role.concepts.find((word) => asset.meaning.includes(word));
      if (!concept) return [];
      const qualifier = role.qualifiers?.find((word) =>
        asset.name.includes(word),
      );
      if (role.qualifiers && !qualifier) return [];
      return [
        {
          asset,
          key: asset.id + "/" + asset.version,
          evidence: term
            ? `名称含“${term}”${qualifier ? "和“" + qualifier + "”" : ""}`
            : `定义提到“${concept}”，请核对用途`,
          // 定义可能只在举例或说明排除项时提到业务词，须由作者手选。
          confirm: !term,
        },
      ];
    }),
  );
}

export function matchTemplate(
  template: Template,
  options: Candidate[][],
  selections: Selection[],
): Selection[] {
  // 先保留所有手选位置，禁止前面的自动匹配占用后面锁定的同一资产。
  const used = new Set(
    selections.filter((s) => s.locked).map((s) => s.key.split("/")[0]),
  );
  return options.map((candidates, index) => {
    const previous = selections[index];
    if (previous?.locked) return previous;
    const matches = candidates.filter(
      (item) => !item.confirm && !used.has(item.asset.id),
    );
    const [only] = matches;
    // 不按列表顺序、别名命中次数或版本号代替作者选择统计口径。
    if (!only || matches.length !== 1) return emptySelection();
    used.add(only.asset.id);
    const group = template.requiredGroup ?? template.preferredGroup ?? "";
    return {
      key: only.key,
      group: only.asset.groups.includes(group) ? group : "",
      locked: false,
    };
  });
}

export function templateSteps(
  template: Template,
  choices: (Candidate | undefined)[],
  selections: Selection[],
  ranking: NonNullable<Step["ranking"]>,
): Step[] {
  if (template.rankingLimit && !ranking) return [];
  return choices.flatMap((candidate, index): Step[] => {
    const selection = selections[index];
    if (!candidate || !selection || (candidate.confirm && !selection.locked))
      return [];
    const { asset } = candidate;
    const { group } = selection;
    if (
      (group && !asset.groups.includes(group)) ||
      (template.requiredGroup && group !== template.requiredGroup)
    )
      return [];
    return [
      {
        asset_id: asset.id,
        version: asset.version,
        group,
        chart: "bar",
        ...(template.rankingLimit && { ranking, limit: template.rankingLimit }),
      },
    ];
  });
}
