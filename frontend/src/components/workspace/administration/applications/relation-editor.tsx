"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { Knowledge, Relation } from "@/core/organization/applications";
import { displayName } from "@/core/organization/knowledge-review";

import { RelationMap } from "./relation-map";

const style =
  "bg-background block w-full min-w-0 rounded-md border p-2 text-sm";

export function RelationEditor({
  draft,
  table,
  select,
  update,
}: {
  draft: Knowledge;
  table: string;
  select: (name: string) => void;
  update: (draft: Knowledge) => void;
}) {
  const [column, setColumn] = useState("");
  const [right, setRight] = useState("");
  const [selectedTarget, setTarget] = useState("");
  const source = draft.tables[table];
  const other = draft.tables[right];
  const from = source?.fields[column];
  const targets = Object.entries(other?.fields ?? {}).filter(
    ([, f]) => f.unique && f.numeric === from?.numeric,
  );
  // 只预填已通过唯一性检查且类型兼容的单列键，关系仍由管理员确认。
  const target =
    selectedTarget || (targets.length === 1 ? (targets[0]?.[0] ?? "") : "");
  const duplicate = draft.relations.some(
    (r) =>
      r.left === table &&
      r.column === column &&
      r.right === right &&
      r.target === target,
  );

  function add() {
    if (duplicate || !from || !targets.some(([key]) => key === target)) return;
    const item: Relation = {
      left: table,
      column,
      right,
      target,
      enabled: false,
      origin: "manual",
    };
    update({ ...draft, relations: [...draft.relations, item] });
    setColumn("");
    setTarget("");
  }

  return (
    <section className="space-y-4 text-sm">
      <RelationMap draft={draft} initial={table} select={select} />
      <div className="space-y-3 rounded-xl border p-4">
        <p className="font-medium">配置多对一关联</p>
        <p className="text-muted-foreground text-xs">
          从明细表的关联字段指向另一张表的单列主键或唯一键。添加后须勾选确认，才会参与公司过滤路径。
        </p>
        <div className="grid gap-3 md:grid-cols-2">
          <label>
            来源表
            <select
              className={style}
              aria-label="来源表"
              value={table}
              onChange={(e) => select(e.target.value)}
            >
              {Object.entries(draft.tables).map(([k, t]) => (
                <option key={k} value={k}>
                  {displayName(k, t.label)}
                </option>
              ))}
            </select>
          </label>
          <label>
            关联字段
            <select
              className={style}
              aria-label="关联字段"
              value={column}
              onChange={(e) => {
                setColumn(e.target.value);
                setTarget("");
              }}
            >
              <option value="">选择来源字段</option>
              {Object.entries(source?.fields ?? {}).map(([k, f]) => (
                <option value={k} key={k}>
                  {displayName(k, f.label)} · {f.type}
                </option>
              ))}
            </select>
          </label>
          <label>
            关联表
            <select
              className={style}
              aria-label="关联表"
              value={right}
              onChange={(e) => {
                setRight(e.target.value);
                setTarget("");
              }}
            >
              <option value="">选择目标表</option>
              {Object.entries(draft.tables)
                .filter(([k]) => k !== table)
                .map(([k, t]) => (
                  <option key={k} value={k}>
                    {displayName(k, t.label)}
                  </option>
                ))}
            </select>
          </label>
          <label>
            目标唯一键
            <select
              className={style}
              aria-label="唯一键"
              disabled={!right || !from || !targets.length}
              value={target}
              title={
                targets.length === 1
                  ? "唯一兼容的单列键，已预填，添加后仍需确认"
                  : undefined
              }
              onChange={(e) => setTarget(e.target.value)}
            >
              <option value="">
                {!right || !from
                  ? "请先选择关联字段及目标表"
                  : targets.length
                    ? "选择唯一键"
                    : "无匹配的单列唯一键"}
              </option>
              {targets.map(([k, f]) => (
                <option value={k} key={k}>
                  {displayName(k, f.label)} · {f.type} ·{" "}
                  {other?.keys?.[k] ?? "唯一键"}
                </option>
              ))}
            </select>
          </label>
        </div>
        {right && from && !targets.length && (
          <p className="text-amber-700 dark:text-amber-300">
            没有与 {column}{" "}
            类型匹配的单列唯一键。请核对来源表、关联方向和字段类型，补齐唯一约束后执行增量学习。视图未提供唯一性信息时不能直接关联。
          </p>
        )}
        {!!other?.composite_keys?.length && (
          <p className="text-muted-foreground text-xs">
            复合键不能拆开使用 ·{" "}
            {other.composite_keys.map((keys) => keys.join(" + ")).join("、")}
          </p>
        )}
        <Button
          variant="outline"
          disabled={!column || !target || duplicate}
          onClick={add}
        >
          {duplicate ? "该关联已存在" : "添加候选关联"}
        </Button>
      </div>
      {draft.relations.map((r, i) => (
        <div
          className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm"
          key={i}
        >
          <label className="flex flex-1 items-center gap-3 break-all">
            <input
              type="checkbox"
              checked={r.enabled}
              onChange={(e) =>
                update({
                  ...draft,
                  relations: draft.relations.map((item, j) =>
                    j === i ? { ...item, enabled: e.target.checked } : item,
                  ),
                })
              }
            />
            {r.left}.{r.column} → {r.right}.{r.target}
            <span className="text-muted-foreground text-xs">
              {r.origin === "foreign"
                ? "数据库外键"
                : r.origin === "suggested"
                  ? "同名唯一键"
                  : r.origin === "semantic"
                    ? "语义候选"
                    : "人工确认"}
            </span>
          </label>
          <input
            className="rounded-md border bg-transparent px-2 py-1"
            maxLength={64}
            placeholder="默认路径留空"
            aria-label="组织路径名"
            value={r.route ?? ""}
            onChange={(e) =>
              update({
                ...draft,
                relations: draft.relations.map((v, j) =>
                  i === j ? { ...v, route: e.target.value } : v,
                ),
              })
            }
          />
          <Button
            size="sm"
            variant="ghost"
            onClick={() =>
              update({
                ...draft,
                relations: draft.relations.filter((_, j) => i !== j),
              })
            }
          >
            移除
          </Button>
        </div>
      ))}
    </section>
  );
}
