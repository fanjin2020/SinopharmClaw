import type { Asset, Step, Workspace } from "./api";
import type { Baseline } from "./balance";

const columns = [
  "月份",
  "指标",
  "分组",
  "单位",
  "基准值",
  "允许差额",
  "独立报表编号",
];
const headers = columns.join("\t");
const amountPattern = /^-?[0-9]{1,22}(?:\.[0-9]{1,10})?$/;
const tolerancePattern = /^[0-9]{1,10}(?:\.[0-9]{1,10})?$/;
export const baselineLimit = 2000;

type Context = {
  assets: Asset[];
  months: string[];
  steps: Step[];
  companies: Workspace["companies"];
  existing: Baseline[];
};

export function parseBaselineRows(
  text: string,
  { assets, months, steps, companies, existing }: Context,
): Baseline[] {
  if (text.length > 1_000_000) throw new Error("粘贴内容过多，请拆分批次。");

  const keyOf = ({ month, asset_id, group }: Baseline) =>
    JSON.stringify([month, asset_id, group]);
  const known = new Set(existing.map(keyOf));
  const rows: Baseline[] = [];
  let foundData = false;
  for (const [index, line] of text
    .replace(/^\uFEFF/, "")
    .split(/\r?\n/)
    .entries()) {
    if (!line.trim()) continue;
    const cells = line.split("\t").map((value) => value.trim());
    if (!foundData && cells.join("\t") === headers) {
      foundData = true;
      continue;
    }
    foundData = true;
    function invalid(reason: string): never {
      throw new Error(`第 ${index + 1} 行 ${reason}`);
    }
    if (cells.length !== columns.length) {
      invalid("需要 7 列，请按表头顺序复制，保留空白分组和容差列。");
    }
    const [
      period = "",
      metric = "",
      org = "",
      unit = "",
      amount = "",
      tolerance = "",
      basis = "",
    ] = cells;
    const month = period
      .replace(/^((?:19|20)[0-9]{2})([0-9]{2})$/, "$1-$2")
      .replace(
        /^((?:19|20)[0-9]{2})[-/]([0-9]{1,2})$/,
        (_, year: string, value: string) => year + "-" + value.padStart(2, "0"),
      );
    if (!months.includes(month)) invalid("月份不在当前回归月份中。");
    const exact = assets.find((item) => item.id === metric);
    const matched = assets.filter((item) => item.name === metric);
    const asset = exact ?? (matched.length === 1 ? matched[0] : undefined);
    if (!asset)
      invalid("指标缺失、未选用或重名，请填写当前已选的指标名称或资产编号。");
    if (!unit || unit !== asset.unit) invalid("单位须与所选指标完全一致。");
    if (
      !amountPattern.test(amount) ||
      !tolerancePattern.test(tolerance || "0")
    ) {
      invalid("金额和允许差额须使用普通十进制小数，允许差额不得为负。");
    }
    if (
      !basis ||
      [...basis].length > 80 ||
      /[<>]/u.test(basis) ||
      basis.includes("\x00")
    ) {
      invalid("请填写有效的独立报表编号，最多 80 字。");
    }

    let group = org;
    const dimension = steps.find(
      (step) => step.asset_id === asset.id && step.version === asset.version,
    )?.group;
    if (!dimension && group) invalid("汇总指标的分组须留空。");
    if (dimension && !group) invalid("缺少分组值。");
    if (
      dimension === "公司" &&
      !companies.some((company) => company.code === group)
    ) {
      const names = companies.filter((company) => company.name === group);
      if (names.length !== 1 || !names[0]) {
        invalid("公司未匹配或名称重名，请填写当前有权访问的公司编码。");
      }
      group = names[0].code;
    }
    if ([...group].length > 200 || group.includes("\x00"))
      invalid("分组值超过限制或含无效字符。");
    const row = {
      month,
      asset_id: asset.id,
      unit,
      group,
      amount,
      tolerance: tolerance || "0",
      basis,
    };
    const key = keyOf(row);
    if (known.has(key)) invalid("与已填或本批次的月份、指标和分组重复。");
    known.add(key);
    rows.push(row);
    if (rows.length + existing.length > baselineLimit) {
      invalid(`最多保留 ${baselineLimit} 项基准。`);
    }
  }
  if (!rows.length) throw new Error("请粘贴至少一行基准。");
  return rows;
}
