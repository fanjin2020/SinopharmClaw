import { z } from "zod";

// 客户端先拒绝未列出的字段，避免把误粘贴的完整账单送到网关。网关独立复核。
const code = z
  .string()
  .min(1)
  .max(80)
  .regex(/^[\p{L}\p{N}_./:+-]+$/u);
const count = z
  .number()
  .int()
  .min(0)
  .max(10 ** 12);
const line = z.strictObject({
  line_id: code,
  request_id: code.nullish(),
  timestamp: z
    .string()
    .max(40)
    .regex(/^20\d\d-\d\d-\d\dT[\d.:+-]+Z?$/),
  inputs: count,
  outputs: count,
  cache: count,
  amount: z.string().regex(/^(0|[1-9]\d{0,15})(\.\d{1,14})?$/),
});
const link = z.strictObject({
  call_id: code,
  request_id: code,
  reference: code,
});
const copy = z.strictObject({
  month: z.string(),
  provider: code,
  project: code,
  app_id: code,
  model: z
    .string()
    .min(1)
    .max(256)
    .regex(/^[\p{L}\p{N}_./:+-]+$/u),
  timezone: z
    .string()
    .max(64)
    .regex(/^[A-Za-z][A-Za-z0-9_+/-]*$/),
  currency: z.string().regex(/^[A-Z]{3}$/),
  discount: z.string().regex(/^(0(\.\d{1,8})?|1(\.0{1,8})?)$/),
  cache_included: z.boolean(),
  decimals: z.number().int().min(0).max(8),
  rounding: z.enum(["half_up", "half_even"]),
  reference: code,
  rows: z.array(line).max(1000),
  links: z.array(link).max(1000).optional(),
});

export type VendorCopy = z.infer<typeof copy>;
export function parseVendorCopy(raw: string, month: string) {
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    throw new Error("请按示例检查 JSON 格式");
  }
  const result = copy.safeParse(value);
  if (!result.success) {
    const path = result.error.issues[0]?.path.join(".");
    throw new Error(
      "请检查脱敏字段和格式，禁止附带其他数据" + (path ? " · " + path : ""),
    );
  }
  if (result.data.month !== month) throw new Error("请切换到副本对应的账期");
  return result.data;
}

export function vendorExample(month: string): VendorCopy {
  return {
    month,
    provider: "vendor-A",
    project: "project-A",
    app_id: "hr",
    model: "model-x",
    timezone: "Asia/Shanghai",
    currency: "CNY",
    discount: "0.8",
    cache_included: true,
    decimals: 6,
    rounding: "half_up",
    reference: "MAP-001",
    rows: [
      {
        line_id: "L-001",
        timestamp: month + "-01T08:00:00+08:00",
        inputs: 100,
        outputs: 20,
        cache: 25,
        amount: "0.000940",
      },
    ],
    links: [],
  };
}

export const categories = {
  vendor_only: "厂商独有",
  platform_only: "平台独有",
  usage: "用量差异",
  price: "价格差异",
  unknown: "不可判定",
  matched: "核对相符",
};

export type Terms = Omit<VendorCopy, "rows" | "links"> & {
  sealed: boolean;
  rate: {
    id: string;
    month: string;
    input_rate: string;
    output_rate: string;
    cache_rate: string;
  } | null;
};

type Totals = { inputs: number; outputs: number; cache: number };
export type VendorItem = {
  category: keyof typeof categories;
  reason: string;
  method: "request" | "aggregate";
  actual: string | null;
  expected: string | null;
  billed: Totals;
  measured: Totals;
  vendor: VendorCopy["rows"];
  platform: (Totals & {
    call_id: string | null;
    run_id: string;
    started: string;
    request_id?: string;
    reference?: string;
    issue?: string | null;
  })[];
};

export type Preview = {
  existing: boolean;
  digest: string;
  terms: Terms;
  items: VendorItem[];
};

export type VendorHistory = {
  count: number;
  page_size: number;
  items: (Terms &
    VendorItem & {
      id: string;
      actor: string;
      created_at: string;
      decision: "verified" | "escalated" | null;
      reviewer: string | null;
      reviewed_at: string | null;
      resolution_reference: string | null;
    })[];
};
