// 模板只声明指标用途、匹配依据与展示约束。计算口径仍由已审核的指标定义。
type Role = {
  label: string;
  concepts: readonly string[];
  qualifiers?: readonly string[];
  exclude?: readonly string[];
  units?: readonly string[];
  excludeUnits?: readonly string[];
};

export type Template = {
  id: string;
  title: string;
  purpose: string;
  roles: readonly Role[];
  rule: string;
  preferredGroup?: string;
  requiredGroup?: string;
  rankingLimit?: number;
};

const currency = ["元", "千元", "万元", "百万元", "亿元", "人民币元"];
const workforce: Role = {
  label: "人员规模指标",
  concepts: [
    "在岗人数",
    "在职人数",
    "期末人数",
    "月末人数",
    "月均人数",
    "员工人数",
    "职工人数",
    "人员规模",
    "员工数",
    "职工数",
    "员工总数",
    "职工总数",
  ],
  exclude: ["离职", "新增", "招聘", "入职", "人均", "占比", "率"],
  units: ["人", "万人"],
};
const revenue = [
  "营业收入",
  "主营业务收入",
  "销售收入",
  "销售额",
  "营业额",
  "营收",
];
const derived = ["人均", "单均", "增长", "变动", "占比", "同比", "环比", "率"];
const planned = ["预算", "计划", "目标"];

export const templates: readonly Template[] = [
  {
    id: "people",
    title: "人员与薪酬结构月报",
    purpose: "分别展示所选月份的人员规模和薪酬指标，按各自的统计口径解读。",
    roles: [
      workforce,
      {
        label: "薪酬结构指标",
        concepts: ["薪酬", "薪资", "工资", "奖金", "人工成本"],
        exclude: [...derived, ...planned],
        units: currency,
      },
    ],
    preferredGroup: "公司",
    rule: "列出两个指标各自的期间、单位和统计口径。",
  },
  {
    id: "sales",
    title: "商业营收与销量分析",
    purpose: "分别展示所选期间的营业收入和销量。",
    roles: [
      {
        label: "营业收入指标",
        concepts: revenue,
        exclude: [...derived, ...planned],
        units: currency,
      },
      {
        label: "销量指标",
        concepts: ["销量", "销售量", "销售数量", "售出数量"],
        exclude: [...derived, ...planned],
        excludeUnits: [...currency, "人", "万人", "%", "％"],
      },
    ],
    preferredGroup: "公司",
    rule: "列出营收与销量各自的期间、单位和统计口径。",
  },
  {
    id: "expenses",
    title: "期间费用与预算复核",
    purpose: "并列展示已发生费用和批准预算，供核对各自的适用期间与统计口径。",
    roles: [
      {
        label: "实际费用指标",
        concepts: ["费用", "实际支出", "支出金额"],
        exclude: [...derived, ...planned],
        units: currency,
      },
      {
        label: "批准预算指标",
        concepts: [
          "批准预算",
          "批复预算",
          "预算批复",
          "核准预算",
          "获批预算",
          "已批预算",
        ],
        exclude: [...derived, "执行", "剩余"],
        units: currency,
      },
    ],
    preferredGroup: "公司",
    rule: "分别说明费用和预算的统计范围，未确认口径一致时不推算执行率。",
  },
  {
    id: "ranking",
    title: "子公司经营榜单",
    purpose: "按公司分组，根据所选经营指标的当期值排名。",
    roles: [
      {
        label: "核心经营指标",
        concepts: [
          ...revenue,
          "月销售",
          "利润",
          "成本",
          "费用",
          "人数",
          "销量",
          "销售量",
        ],
      },
    ],
    requiredGroup: "公司",
    rankingLimit: 5,
    rule: "注明指标口径和统计期间。",
  },
  {
    id: "efficiency",
    title: "各公司经营产出与人员规模对标",
    purpose: "按公司分别展示经营产出与人员规模，供对照两项指标的统计口径。",
    roles: [
      {
        label: "经营产出指标",
        concepts: [...revenue, "利润", "产值"],
        exclude: [...derived, ...planned],
        units: currency,
      },
      workforce,
    ],
    requiredGroup: "公司",
    rule: "注明两项指标各自的期间与口径，禁止跨口径直接相除。",
  },
  {
    id: "risk",
    title: "期末库存或应收余额",
    purpose: "展示一项库存或应收指标的期末余额。",
    roles: [
      {
        label: "期末余额指标",
        concepts: ["库存", "存货", "应收"],
        qualifiers: ["期末", "月末", "年末", "季末"],
        exclude: [...derived, "周转", "平均", "增减"],
        excludeUnits: ["天", "人", "万人", "%", "％"],
      },
    ],
    preferredGroup: "公司",
    rule: "说明期末时点口径，禁止将多个时点的余额直接相加。",
  },
];
