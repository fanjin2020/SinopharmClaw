"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { SourcePath } from "@/core/api/business-routes";
import type { Source } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

interface Endpoint {
  title: string;
  route: string;
  method: "POST" | "GET";
  path: SourcePath;
  company_field: string;
  value_field: string;
  parameters: string[];
  columns: Record<string, { label: string; type: string }>;
}
const style = "bg-background w-full rounded-md border p-2 text-sm";

export function ApiMapping({ source }: { source?: Source }) {
  const [doc, setDoc] = useState("");
  const [choices, list] = useState<Endpoint[]>([]);
  const [index, select] = useState(0);
  const [picked, choose] = useState<Endpoint>();
  const [method, change] = useState(source?.method ?? "GET");
  const [error, fail] = useState("");
  const [busy, setBusy] = useState(false);
  const current = choices[index];
  const labels = picked
    ? Object.fromEntries(
        Object.entries(picked.columns).map(([k, v]) => [k, v.label]),
      )
    : (source?.api_labels ?? {});
  async function parse() {
    fail("");
    setBusy(true);
    list([]);
    select(0);
    try {
      if (doc.length > 2000000)
        throw new Error("单次最多 2 MB，请按业务域拆分");
      list(
        await directoryApi<Endpoint[]>(
          "applications/api-catalog",
          "POST",
          JSON.parse(doc) as unknown,
        ),
      );
    } catch (e) {
      fail(
        e instanceof SyntaxError
          ? "请检查 JSON 格式"
          : e instanceof Error
            ? e.message
            : "无法解析接口",
      );
    } finally {
      setBusy(false);
    }
  }
  function param(name: RegExp) {
    return picked?.parameters.find((p) => name.test(p)) ?? "";
  }
  return (
    <>
      <details
        className="bg-muted/30 space-y-3 rounded-xl border p-3 md:col-span-2"
        open
      >
        <summary className="cursor-pointer font-medium">
          导入 OpenAPI 3 / Swagger 2
        </summary>
        <p className="text-muted-foreground text-xs">
          仅解析脱敏
          JSON。不会按文档自动访问地址，固定地址请在上方核对。已有接口也可以跳过导入，保存后直接学习响应。
        </p>
        <textarea
          aria-label="接口定义 JSON"
          rows={3}
          value={doc}
          className={style}
          onChange={(e) => setDoc(e.target.value)}
          placeholder="粘贴接口定义，移除令牌、示例个人信息及密钥"
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => void parse()}
          disabled={busy || !doc.trim()}
        >
          解析接口定义
        </Button>
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        {current && (
          <div className="space-y-2">
            <select
              className={style}
              aria-label="选择查询接口"
              value={index}
              onChange={(e) => select(Number(e.target.value))}
            >
              {choices.map((c, i) => (
                <option key={i} value={i}>
                  {c.method} {c.route} · {c.title} ·{" "}
                  {c.path ? c.path : "根数组"}
                </option>
              ))}
            </select>
            <p>
              响应字段 {Object.keys(current.columns).length} 项 · 请求参数{" "}
              {current.parameters.length
                ? current.parameters.join("、")
                : "未声明"}
            </p>
            <div className="flex max-h-32 flex-wrap gap-1 overflow-y-auto">
              {Object.entries(current.columns).map(([k, v]) => (
                <span
                  key={k}
                  className="bg-background rounded border px-2 py-1 text-xs"
                >
                  {v.label} · {k}
                </span>
              ))}
            </div>
            <Button
              size="sm"
              type="button"
              onClick={() => {
                choose(current);
                change(current.method);
              }}
            >
              使用此映射
            </Button>
          </div>
        )}
      </details>
      <input type="hidden" name="api_labels" value={JSON.stringify(labels)} />
      <div
        className="grid gap-3 md:col-span-2 md:grid-cols-2"
        key={picked ? picked.route + picked.path + picked.method : "manual"}
      >
        <label>
          请求方式
          <select
            name="method"
            className={style}
            value={method}
            onChange={(e) => change(e.target.value as "GET" | "POST")}
          >
            <option>GET</option>
            <option>POST</option>
          </select>
        </label>
        {method === "POST" ? (
          <label className="flex items-center gap-2">
            <input
              name="readonly_post"
              type="checkbox"
              required
              defaultChecked={source?.readonly_post && !picked}
            />
            已核实这是只读查询，不会写入业务数据
          </label>
        ) : (
          <span />
        )}
        <label>
          结果数组路径
          <Input
            name="path"
            placeholder="如 data.rows，根数组留空"
            defaultValue={picked?.path ?? source?.path}
          />
        </label>
        <label>
          公司编码字段
          <Input
            name="company_field"
            required
            placeholder="company_code"
            defaultValue={picked?.company_field ?? source?.company_field}
          />
        </label>
        <label>
          数值字段
          <Input
            name="value_field"
            placeholder="如 amount"
            defaultValue={picked?.value_field ?? source?.value_field}
          />
        </label>
        <label>
          分布维度
          <Input name="group_field" defaultValue={source?.group_field} />
        </label>
        <label>
          页码参数
          <Input
            name="page_param"
            placeholder="如 page，从 1 开始"
            defaultValue={
              picked
                ? param(/^(page|pageNum|pageIndex|page_no)$/i)
                : source?.page_param
            }
          />
        </label>
        <label>
          页大小参数
          <Input
            name="size_param"
            placeholder="如 pageSize"
            defaultValue={
              picked
                ? param(/^(size|limit|pageSize|page_size)$/i)
                : source?.size_param
            }
          />
        </label>
        <label>
          每页记录数
          <Input
            name="page_size"
            type="number"
            min={1}
            max={5000}
            defaultValue={source?.page_size ?? 500}
          />
        </label>
        <label>
          总记录数字段
          <Input
            name="total_field"
            placeholder="默认 total，支持 data.total"
            defaultValue={source?.total_field}
          />
        </label>
        <label>
          分页记录唯一键
          <Input
            name="record_keys"
            placeholder="默认 id，组合键如 order_id,line_id"
            defaultValue={source?.record_keys?.join(",")}
          />
        </label>
        <label>
          响应页码字段
          <Input
            name="page_field"
            placeholder="如 data.page，选填"
            defaultValue={source?.page_field}
          />
        </label>
        <label>
          响应快照字段
          <Input
            name="snapshot_field"
            placeholder="如 data.snapshot，选填"
            defaultValue={source?.snapshot_field}
          />
        </label>
        <label>
          OAuth 客户端标识
          <Input
            autoComplete="off"
            name="client_id"
            placeholder="使用固定令牌时留空"
            defaultValue={source?.client_id}
          />
        </label>
        <label>
          同主机令牌路径
          <Input
            name="token_path"
            placeholder="/oauth/token"
            defaultValue={source?.token_path}
          />
        </label>
      </div>
    </>
  );
}

export function CodeMapping({ source }: { source?: Source }) {
  return (
    <label className="block space-y-1">
      公司编码映射（可选）
      <textarea
        name="company_map"
        className={style}
        rows={3}
        placeholder="每行一条，平台编码=来源编码，例如 61003=A1"
        defaultValue={Object.entries(source?.company_map ?? {})
          .map(([k, v]) => k + "=" + v)
          .join("\n")}
      />
      <span className="text-muted-foreground text-xs">
        留空时使用平台编码。一旦填写，所查公司必须逐一映射且不得重复。
      </span>
    </label>
  );
}

export function readMapping(text: string) {
  const map = new Map<string, string>();
  const external = new Set<string>();
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) continue;
    const parts = line.split("=").map((s) => s.trim());
    const [a, b] = parts;
    if (parts.length !== 2 || !a || !b || map.has(a))
      throw new Error("请检查映射格式和重复的平台公司编码");
    if (external.has(b)) throw new Error("来源公司编码不能重复");
    external.add(b);
    map.set(a, b);
  }
  return Object.fromEntries(map);
}
