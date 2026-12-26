"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import type { GlossaryRef } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

export type EnterpriseTerm = {
  domain: string;
  name: string;
  definition: string;
  unit: string;
  aliases: string;
  field_type?: string;
  rules?: Record<string, string> | null;
  allow_model_description?: boolean;
};
type Edition = {
  term: EnterpriseTerm;
  version: number;
  published_at: string;
  reviewer_id: string;
};
type Entry = {
  id: string;
  revision: number;
  owner_id: string;
  draft: EnterpriseTerm;
  published: Edition | null;
  history: Edition[];
};
const empty: EnterpriseTerm = {
  domain: "",
  name: "",
  definition: "",
  unit: "",
  aliases: "",
};
const path = "enterprise-glossary";
const fields = [
  ["domain", "业务领域", 60],
  ["name", "术语名称", 80],
  ["definition", "业务定义", 500],
  ["unit", "单位", 32],
  ["aliases", "别名", 240],
] as const;
const glossaryRules = [
  ["population", "人群范围"],
  ["grain", "统计粒度"],
  [
    "aggregation",
    "聚合方式",
    [
      "合计",
      "平均值",
      "去重数",
      "记录数",
      "非空数",
      "最大值",
      "最小值",
      "分布",
    ],
  ],
  ["dedup_key_type", "去重键类型"],
  ["time_additivity", "时间轴可加性", ["可加", "半可加", "不可加"]],
  ["dimension", "量纲"],
  ["code_system", "主数据编码体系"],
  ["calendar", "日历"],
  ["cardinality", "映射基数", ["一对一", "多对一", "多对多"]],
  ["leading_zero", "前导零", ["保留", "不保留"]],
  ["validity", "有效期"],
  ["usage_scope", "适用范围"],
] as const;

export function GlossaryRulesForm({
  rules,
  update,
}: {
  rules?: Record<string, string> | null;
  update: (rules: Record<string, string>) => void;
}) {
  return (
    <details className="space-y-2 rounded-md border p-2">
      <summary className="cursor-pointer text-sm">结构化口径</summary>
      <div className="grid gap-2 md:grid-cols-2">
        {glossaryRules.map(([key, label, choices]) => (
          <label key={key} className="text-sm">
            {label}
            {choices ? (
              <select
                className="bg-background block w-full rounded-md border p-2"
                value={rules?.[key] ?? ""}
                onChange={(e) => update({ ...rules, [key]: e.target.value })}
              >
                <option value="">未登记</option>
                {choices.map((value) => (
                  <option key={value}>{value}</option>
                ))}
              </select>
            ) : (
              <Input
                maxLength={100}
                value={rules?.[key] ?? ""}
                onChange={(e) => update({ ...rules, [key]: e.target.value })}
              />
            )}
          </label>
        ))}
      </div>
    </details>
  );
}

export function EnterpriseGlossary({
  onApply,
  disabled,
  fieldLabel,
  defaultOpen = false,
}: {
  onApply?: (term: EnterpriseTerm, reference: GlossaryRef) => boolean;
  disabled?: boolean;
  fieldLabel?: string;
  defaultOpen?: boolean;
}) {
  const { user } = useAuth();
  const client = useQueryClient();
  const [open, setOpen] = useState(defaultOpen);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Entry>();
  const [draft, setDraft] = useState<EnterpriseTerm>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const admin = user?.system_role === "admin" && !user.disabled;
  const queryKey = [path, user?.id];
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) =>
      directoryApi<{ items: Entry[]; truncated: boolean }>(
        path,
        "GET",
        undefined,
        signal,
      ),
    enabled: open && !!admin,
  });
  if (!admin) return null;
  const needle = search.trim().toLocaleLowerCase();
  const items = (query.data?.items ?? []).filter(({ draft: item }) =>
    [item.name, item.domain, item.aliases].some((value) =>
      value.toLocaleLowerCase().includes(needle),
    ),
  );
  async function run(action: () => Promise<void>) {
    if (pending) return;
    setPending(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (error) {
      setError(
        error instanceof Error ? error.message : "操作失败，请刷新后重试。",
      );
    } finally {
      setPending(false);
    }
  }
  return (
    <details
      open={open}
      className="space-y-3 rounded-lg border p-3"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer font-medium">企业术语库</summary>
      {open && (
        <>
          <p className="text-muted-foreground text-xs">
            引用绑定当前已审核版本。请核对本应用业务口径，再保存草稿。
          </p>
          <div className="flex flex-wrap gap-2">
            <Input
              className="max-w-xs"
              aria-label="查找企业术语"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="搜索领域、名称或别名"
            />
            <Button
              type="button"
              size="sm"
              disabled={pending}
              onClick={() => {
                setSelected(undefined);
                setDraft(empty);
              }}
            >
              新增术语
            </Button>
          </div>
          {query.isFetching && <p role="status">正在读取术语…</p>}
          {query.isError && <p role="alert">术语库暂不可用，请刷新后重试。</p>}
          {query.data?.truncated && (
            <p className="text-xs">当前列表最多展示 300 条。</p>
          )}
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          )}
          {notice && (
            <p role="status" className="text-sm">
              {notice}
            </p>
          )}
          {draft && (
            <div className="grid gap-2 rounded-lg border p-3">
              {fields.map(([key, label, limit]) => (
                <label key={key} className="text-sm">
                  {label}
                  <Input
                    maxLength={limit}
                    value={draft[key]}
                    disabled={
                      pending ||
                      (!!selected && (key === "domain" || key === "name"))
                    }
                    onChange={(event) =>
                      setDraft({ ...draft, [key]: event.target.value })
                    }
                  />
                </label>
              ))}
              <label className="text-sm">
                适用字段类型
                <select
                  className="bg-background block w-full rounded-md border p-2"
                  value={draft.field_type ?? ""}
                  disabled={pending}
                  onChange={(e) =>
                    setDraft({ ...draft, field_type: e.target.value })
                  }
                >
                  <option value="">不限类型</option>
                  {["数值", "文本", "日期", "布尔"].map((type) => (
                    <option key={type}>{type}</option>
                  ))}
                </select>
              </label>
              <GlossaryRulesForm
                rules={draft.rules}
                update={(rules) => setDraft({ ...draft, rules })}
              />
              <label className="text-sm">
                <input
                  type="checkbox"
                  checked={draft.allow_model_description ?? false}
                  disabled={pending}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      allow_model_description: e.target.checked,
                    })
                  }
                />{" "}
                审核通过后允许将本版释义发送给配置的模型
              </label>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  type="button"
                  disabled={
                    pending ||
                    !draft.domain.trim() ||
                    !draft.name.trim() ||
                    !draft.definition.trim()
                  }
                  onClick={() =>
                    void run(async () => {
                      await directoryApi(
                        ...(selected
                          ? ([
                              `${path}/${encodeURIComponent(selected.id)}`,
                              "PUT",
                            ] as const)
                          : ([path, "POST"] as const)),
                        { ...draft, revision: selected?.revision ?? 0 },
                      );
                      await client.invalidateQueries({ queryKey });
                      setDraft(undefined);
                      setNotice("已保存术语草稿，请核对后发布。");
                    })
                  }
                >
                  保存术语草稿
                </Button>
                <Button
                  size="sm"
                  type="button"
                  variant="outline"
                  disabled={pending}
                  onClick={() => setDraft(undefined)}
                >
                  取消
                </Button>
              </div>
            </div>
          )}
          <div className="max-h-96 space-y-2 overflow-auto">
            {!items.length && !query.isFetching && !query.isError && (
              <p className="text-sm">暂无匹配术语。</p>
            )}
            {items.map((item) => (
              <article
                key={item.id}
                className="space-y-2 rounded-lg border p-3 text-sm"
              >
                <strong>
                  {item.draft.domain} / {item.draft.name}
                </strong>
                <p>
                  {item.published?.term.definition ?? item.draft.definition}
                </p>
                <p className="text-muted-foreground text-xs">
                  维护人 {item.owner_id} · 草稿修订 {item.revision} ·{" "}
                  {item.published
                    ? "已发布 V" + item.published.version
                    : "当前未发布"}
                </p>
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    type="button"
                    variant="outline"
                    disabled={pending || !!draft}
                    onClick={() => {
                      setSelected(item);
                      setDraft(item.draft);
                    }}
                  >
                    编辑草稿
                  </Button>
                  {(["publish", "disable"] as const).map((action) => {
                    const enable = action === "publish";
                    return (
                      <Button
                        key={action}
                        size="sm"
                        type="button"
                        variant="outline"
                        disabled={
                          pending ||
                          !!draft ||
                          (enable
                            ? item.published?.version === item.revision
                            : !item.published)
                        }
                        onClick={() => {
                          if (
                            !window.confirm(
                              (enable ? "审核并发布 " : "停用 ") +
                                item.draft.name +
                                "？",
                            )
                          )
                            return;
                          void run(async () => {
                            await directoryApi(
                              `${path}/${encodeURIComponent(item.id)}/state/${action}`,
                              "POST",
                              { revision: item.revision },
                            );
                            await client.invalidateQueries({ queryKey });
                            setNotice(
                              enable
                                ? "术语已审核发布。"
                                : "术语已停用，后续无法引用。",
                            );
                          });
                        }}
                      >
                        {enable ? "审核发布" : "停用"}
                      </Button>
                    );
                  })}
                  {onApply && (
                    <Button
                      size="sm"
                      type="button"
                      disabled={
                        pending ||
                        Boolean(disabled) ||
                        !fieldLabel ||
                        !item.published
                      }
                      onClick={() => {
                        const version = item.published?.version;
                        if (version === undefined) return;
                        void run(async () => {
                          const term = await directoryApi<EnterpriseTerm>(
                            `${path}/${encodeURIComponent(item.id)}/versions/${version}`,
                          );
                          if (onApply(term, { term_id: item.id, version }))
                            setNotice(
                              "已引用术语 V" +
                                version +
                                "，请核对并保存本应用草稿。",
                            );
                        });
                      }}
                    >
                      {fieldLabel
                        ? "引用到「" + fieldLabel + "」"
                        : "引用到当前字段"}
                    </Button>
                  )}
                </div>
                {!!item.history.length && (
                  <details className="text-xs">
                    <summary>发布历史</summary>
                    {item.history.map((version) => (
                      <p className="mt-1" key={version.version}>
                        V{version.version} ·{" "}
                        {new Date(version.published_at).toLocaleString()} ·
                        审核人 {version.reviewer_id}
                        <span className="block">{version.term.definition}</span>
                      </p>
                    ))}
                  </details>
                )}
              </article>
            ))}
          </div>
        </>
      )}
    </details>
  );
}
