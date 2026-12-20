"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export type DatabaseObject = { name: string; kind: "table" | "view" };
export const TABLE_LIMIT = 128;
const PAGE_SIZE = 32;

// 搜索和翻页只改变当前显示的对象，勾选范围由上层按模式统一维护。
export function DatabaseObjectList({
  objects,
  selected,
  disabled,
  update,
}: {
  objects: DatabaseObject[];
  selected: string[];
  disabled: boolean;
  update: (names: string[]) => void;
}) {
  const [term, search] = useState("");
  const [kind, setKind] = useState("all");
  const [onlySelected, filterSelected] = useState(false);
  const [page, go] = useState(0);
  const checked = new Set(selected);
  const keyword = term.trim().toLowerCase();
  const matches = objects.filter(
    (item) =>
      (kind === "all" || kind === item.kind) &&
      (!onlySelected || checked.has(item.name)) &&
      item.name.toLowerCase().includes(keyword),
  );
  const pages = Math.max(1, Math.ceil(matches.length / PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  const visible = matches.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);
  const pageNames = new Set(visible.map((item) => item.name));
  const remaining = selected.filter((name) => !pageNames.has(name));
  // 超过单个来源上限时允许逐页勾选，不截断用户的选择。
  const batch =
    matches.length <= TABLE_LIMIT &&
    selected.length +
      matches.filter((item) => !checked.has(item.name)).length <=
      TABLE_LIMIT
      ? matches
      : visible;
  const combined = [
    ...new Set([...selected, ...batch.map((item) => item.name)]),
  ];

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Input
          className="min-w-36 flex-1"
          aria-label="搜索表或视图"
          placeholder="搜索表或视图"
          value={term}
          onChange={(event) => {
            search(event.target.value);
            go(0);
          }}
        />
        <select
          className="bg-background rounded-md border px-2 py-1.5"
          aria-label="对象类型"
          value={kind}
          onChange={(event) => {
            setKind(event.target.value);
            go(0);
          }}
        >
          <option value="all">全部类型</option>
          <option value="table">表</option>
          <option value="view">视图</option>
        </select>
        <label className="flex cursor-pointer items-center gap-1.5 py-1">
          <input
            type="checkbox"
            checked={onlySelected}
            onChange={(event) => {
              filterSelected(event.target.checked);
              go(0);
            }}
          />
          只看已选
        </label>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-1 text-xs">
        <span className="text-muted-foreground">
          匹配 {matches.length} / {objects.length}
        </span>
        <div className="flex flex-wrap items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            disabled={
              disabled ||
              combined.length === selected.length ||
              combined.length > TABLE_LIMIT
            }
            onClick={() => update(combined)}
          >
            {batch === matches ? "全选筛选结果" : "选择本页"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={disabled || remaining.length === selected.length}
            onClick={() => update(remaining)}
          >
            取消本页选择
          </Button>
        </div>
      </div>
      <div
        key={JSON.stringify([term, kind, onlySelected, current])}
        className="max-h-[40dvh] min-h-24 divide-y overflow-y-auto rounded-lg border text-sm"
      >
        {!visible.length && (
          <p className="text-muted-foreground p-6 text-center">
            {!objects.length
              ? "此模式没有可见的业务表或视图"
              : onlySelected && !selected.length
                ? "尚未选择，请取消「只看已选」后勾选。"
                : "没有匹配的表或视图，请调整筛选条件。"}
          </p>
        )}
        {visible.map(({ name, kind: type }) => {
          const active = checked.has(name);
          const locked = disabled || (!active && checked.size >= TABLE_LIMIT);
          return (
            <label
              key={type + name}
              className={
                "hover:bg-muted/60 flex items-center gap-3 px-3 py-2.5 " +
                (locked ? "cursor-not-allowed opacity-60" : "cursor-pointer") +
                (active ? " bg-muted/35" : "")
              }
            >
              <input
                type="checkbox"
                aria-label={name}
                className="size-4 shrink-0"
                checked={active}
                disabled={locked}
                onChange={(event) =>
                  update(
                    event.target.checked
                      ? [...selected, name]
                      : selected.filter((x) => x !== name),
                  )
                }
              />
              <span className="min-w-0 flex-1 break-all">{name}</span>
              <span className="bg-muted text-muted-foreground rounded px-2 py-1 text-xs">
                {type === "table" ? "表" : "视图"}
              </span>
            </label>
          );
        })}
      </div>
      {pages > 1 && (
        <div className="flex items-center justify-end gap-3 text-xs">
          <Button
            size="sm"
            variant="outline"
            disabled={!current}
            onClick={() => go(current - 1)}
          >
            上一页
          </Button>
          {current + 1} / {pages}
          <Button
            size="sm"
            variant="outline"
            disabled={current + 1 === pages}
            onClick={() => go(current + 1)}
          >
            下一页
          </Button>
        </div>
      )}
      {combined.length > TABLE_LIMIT && (
        <p className="text-xs text-amber-700 dark:text-amber-400">
          最多选择 {TABLE_LIMIT} 个对象，请缩小筛选范围或逐项勾选。
        </p>
      )}
    </>
  );
}
