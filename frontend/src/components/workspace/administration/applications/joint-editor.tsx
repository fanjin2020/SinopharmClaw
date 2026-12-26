"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { scrollToLineageTarget } from "@/core/organization/admin-links";

import {
  selectStyle,
  type DeskProps,
  type Rule,
  type InputMetric,
} from "./intelligence-types";
import { JointDepartmentApproval } from "./joint-department-approval";
import { PublishedJointPreview } from "./published-joint-preview";

const part = (label: string): InputMetric => ({
  label,
  source_id: "",
  app_id: "",
  metric: "",
});
const initial = (): Rule => ({
  name: "",
  unit: "",
  aliases: "",
  formula: "",
  roles: [],
  parts: [part("A"), part("B")],
});

export function JointEditor({
  base,
  catalog,
  run,
  busy,
}: DeskProps & { base: `applications/${string}/` }) {
  const [draft, set] = useState(initial);
  const [editing, edit] = useState<{ id: string; revision: number }>();
  const [proposal, setProposal] = useState("");
  const { sources, rules, roles, proposals = [] } = catalog;
  function update(index: number, fields: Partial<InputMetric>) {
    set({
      ...draft,
      parts: draft.parts.map((p, i) => (i === index ? { ...p, ...fields } : p)),
    });
  }
  function reset() {
    set(initial());
    edit(undefined);
    setProposal("");
  }
  async function save() {
    if (
      await run(
        ...(editing
          ? ([`joint/${editing.id}`, "PUT"] as const)
          : ([
              proposal
                ? (`joint/proposals/${proposal}/draft` as const)
                : "joint",
              "POST",
            ] as const)),
        { ...draft, revision: editing?.revision ?? 0 },
      )
    )
      reset();
  }
  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <h3 className="font-semibold">联合指标 · {rules.length}</h3>
        <p className="text-muted-foreground">
          选择不同数据库或接口中已发布的指标。每个来源分别按提问人的权限汇总，按公司编码和期间对齐后计算。请核对币种、金额单位和人员口径。
        </p>
      </header>
      {proposals.length > 0 && (
        <section className="space-y-2" aria-label="跨应用对比提案">
          <h4 className="font-medium">跨应用对比提案</h4>
          {proposals.map((item) => (
            <div
              key={item.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"
            >
              <p>{item.parts.map((p) => p.metric).join(" · ")}</p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy || !!editing || !!proposal || item.stale}
                onClick={() => {
                  setProposal(item.id);
                  set({ ...initial(), parts: item.parts });
                }}
              >
                {item.stale ? "来源版本已变化" : "采用提案填写草稿"}
              </Button>
            </div>
          ))}
        </section>
      )}
      {rules.map((r) => (
        <article
          key={r.id}
          id={"lineage-joint-" + r.id}
          ref={scrollToLineageTarget}
          className="space-y-2 rounded-xl border p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <strong>
              {r.draft.name} · v{r.revision}
            </strong>
            <span
              className={r.stale ? "text-destructive" : "text-muted-foreground"}
            >
              {r.stale
                ? "来源发生变化，请复核"
                : r.active
                  ? r.changed
                    ? "旧版生效中，草稿待发布"
                    : "已发布"
                  : "待发布"}
            </span>
          </div>
          <p className="font-mono">
            {r.draft.formula} {r.draft.unit}
          </p>
          {r.draft.parts.map((p) => {
            const src = sources.find((s) => s.source_id === p.source_id);
            return (
              <p key={p.label}>
                {p.label} · {src ? src.app + " / " + src.name : "来源已失效"} ·{" "}
                {p.metric}
              </p>
            );
          })}
          <p className="text-muted-foreground">
            入口角色 ·{" "}
            {r.draft.roles
              .map(
                (id) =>
                  roles.find((role) => role.id === id)?.name ?? "角色已失效",
              )
              .join("、")}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={busy || !!proposal}
              onClick={() => {
                edit({ id: r.id, revision: r.revision });
                // 已失效的角色不会出现在可选列表，编辑时须移除并由管理员重新选择。
                set({
                  ...r.draft,
                  roles: r.draft.roles.filter((id) =>
                    roles.some((role) => role.id === id),
                  ),
                });
              }}
            >
              编辑草稿
            </Button>
            {(!r.active ||
              r.changed ||
              r.stale ||
              r.draft.department_alignment) && (
              <Button
                size="sm"
                disabled={busy || !!editing}
                onClick={() => {
                  if (
                    window.confirm(
                      "已核对各来源的口径、单位和入口角色，确认发布此版本？",
                    )
                  )
                    void run(`joint/${r.id}/publish`, "POST", {
                      revision: r.revision,
                    });
                }}
              >
                审核发布
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              disabled={busy || !!editing}
              onClick={() => {
                if (
                  window.confirm(
                    r.active
                      ? "停用后用户无法继续执行此联合分析，确认停用？"
                      : "确认删除该草稿？",
                  )
                )
                  void run(
                    `joint/${r.id}/${r.active ? "disable" : "remove"}`,
                    "POST",
                    { revision: r.revision },
                  );
              }}
            >
              {r.active ? "停用" : "删除草稿"}
            </Button>
          </div>
          {r.active && !r.stale && (
            <PublishedJointPreview
              key={r.id + "/" + r.revision}
              path={`${base}joint/${encodeURIComponent(r.id)}`}
            />
          )}
        </article>
      ))}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <fieldset disabled={busy} className="space-y-4 rounded-xl border p-4">
          <h3 className="font-semibold">
            {editing
              ? "编辑联合指标 · v" + editing.revision
              : proposal
                ? "填写提案对应的联合草稿"
                : "新建联合指标"}
          </h3>
          {sources.length < 2 && (
            <p className="text-muted-foreground">
              请先在两个不同来源的指标中心发布指标。
            </p>
          )}
          <div className="grid gap-3 sm:grid-cols-3">
            <label>
              联合指标名称
              <Input
                required
                value={draft.name}
                onChange={(e) => set({ ...draft, name: e.target.value })}
                placeholder="人均收入"
              />
            </label>
            <label>
              结果单位
              <Input
                value={draft.unit}
                onChange={(e) => set({ ...draft, unit: e.target.value })}
                placeholder="元/人"
              />
            </label>
            <label>
              业务别名
              <Input
                value={draft.aliases}
                onChange={(e) => set({ ...draft, aliases: e.target.value })}
                placeholder="使用逗号分隔"
              />
            </label>
          </div>
          {draft.parts.map((p, i) => {
            const src = sources.find((s) => s.source_id === p.source_id);
            return (
              <div
                key={i}
                className="bg-muted/30 grid items-end gap-2 rounded-lg p-2 sm:grid-cols-[4rem_minmax(0,1fr)_minmax(0,1fr)_auto]"
              >
                <label>
                  代号
                  <Input
                    required
                    aria-label={"输入 " + (i + 1) + " 代号"}
                    value={p.label}
                    onChange={(e) => update(i, { label: e.target.value })}
                  />
                </label>
                <label className="min-w-0">
                  应用 / 来源
                  <select
                    className={selectStyle}
                    disabled={!!proposal}
                    required
                    aria-label={"输入 " + (i + 1) + " 来源"}
                    value={src?.source_id ?? ""}
                    onChange={(e) => {
                      const s = sources.find(
                        (v) => v.source_id === e.target.value,
                      );
                      update(i, {
                        source_id: s?.source_id ?? "",
                        app_id: s?.app_id ?? "",
                        metric: s?.metrics[0]?.name ?? "",
                      });
                    }}
                  >
                    <option value="">选择来源</option>
                    {sources.map((s) => (
                      <option key={s.source_id} value={s.source_id}>
                        {s.app} / {s.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="min-w-0">
                  已发布指标
                  <select
                    disabled={!!proposal}
                    required
                    className={selectStyle}
                    aria-label={"输入 " + (i + 1) + " 指标"}
                    value={p.metric}
                    onChange={(e) => update(i, { metric: e.target.value })}
                  >
                    <option value="">选择指标</option>
                    {src?.metrics.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.name} {m.unit}
                      </option>
                    ))}
                  </select>
                </label>
                <Button
                  type="button"
                  variant="ghost"
                  disabled={!!proposal || draft.parts.length <= 2}
                  onClick={() =>
                    set({
                      ...draft,
                      parts: draft.parts.filter((_, n) => i !== n),
                    })
                  }
                >
                  移除
                </Button>
              </div>
            );
          })}
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={!!proposal || draft.parts.length >= 8}
            onClick={() =>
              set({
                ...draft,
                parts: [
                  ...draft.parts,
                  part(
                    Array.from("ABCDEFGH").find(
                      (k) => !draft.parts.some((p) => p.label === k),
                    ) ?? "",
                  ),
                ],
              })
            }
          >
            添加输入
          </Button>
          <label className="block">
            联合计算公式
            <Input
              value={draft.formula}
              required
              placeholder="例如 [A]/[B]，须引用全部输入"
              onChange={(e) => set({ ...draft, formula: e.target.value })}
            />
          </label>
          <JointDepartmentApproval
            value={draft.department_alignment}
            update={(department_alignment) =>
              set({ ...draft, department_alignment })
            }
          />
          <div className="space-y-2">
            <h4>入口角色</h4>
            <p className="text-muted-foreground text-xs">
              至少选一个角色。用户还须具备所有输入应用及来源指标的权限。
            </p>
            {!roles.length && <p>请先在角色管理中关联本应用。</p>}
            <div className="flex flex-wrap gap-3">
              {roles.map((r) => (
                <label key={r.id}>
                  <input
                    type="checkbox"
                    checked={draft.roles.includes(r.id)}
                    onChange={(e) =>
                      set({
                        ...draft,
                        roles: e.target.checked
                          ? [...draft.roles, r.id]
                          : draft.roles.filter((id) => id !== r.id),
                      })
                    }
                  />{" "}
                  {r.name}
                </label>
              ))}
            </div>
          </div>
          <div className="flex gap-2">
            <Button
              type="submit"
              disabled={!draft.roles.length || sources.length < 2}
            >
              保存联合草稿
            </Button>
            {(editing != null || proposal.length > 0) && (
              <Button variant="outline" type="button" onClick={reset}>
                取消编辑
              </Button>
            )}
          </div>
        </fieldset>
      </form>
    </div>
  );
}
