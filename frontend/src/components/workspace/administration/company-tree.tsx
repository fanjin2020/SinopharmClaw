"use client";

import { Building2, ChevronDown, ChevronRight, Network } from "lucide-react";
import { useMemo, useState } from "react";

import { Input } from "@/components/ui/input";
import type { Unit } from "@/core/organization/directory";
import { cn } from "@/lib/utils";

export function CompanyTree({
  units,
  showDepartments = false,
  selected,
  onSelect,
}: {
  units: Unit[];
  showDepartments?: boolean;
  selected: string;
  onSelect: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const { children, matches } = useMemo(() => {
    const children = new Map<string, Unit[]>(),
      matches = new Set<string>();
    const active = units.filter((u) => showDepartments || u.kind === "company");
    const byId = new Map(active.map((u) => [u.id, u]));
    const parent = (u: Unit) =>
      u.parent_id && byId.has(u.parent_id)
        ? u.parent_id
        : u.kind === "department" && u.company_id && byId.has(u.company_id)
          ? u.company_id
          : "";
    for (const unit of active) {
      const key = parent(unit);
      if (!children.has(key)) children.set(key, []);
      children.get(key)?.push(unit);
      // 搜索保留命中节点的全部祖先，避免同名部门失去组织上下文。
      if (
        query.trim() &&
        (unit.name + unit.code)
          .toLowerCase()
          .includes(query.toLowerCase().trim())
      ) {
        let node: Unit | undefined = unit;
        while (node && !matches.has(node.id)) {
          matches.add(node.id);
          node = byId.get(parent(node));
        }
      }
    }
    return { children, matches };
  }, [units, showDepartments, query]);
  function branch(id: string, depth: number): React.ReactNode {
    return children.get(id)?.map((unit) => {
      if (query.trim() && !matches.has(unit.id)) return null;
      const open =
        Boolean(query.trim()) ||
        (depth === 0 && !expanded.has(unit.id)) ||
        (depth > 0 && expanded.has(unit.id));
      const has = children.has(unit.id);
      const Icon = unit.kind === "company" ? Building2 : Network;
      return (
        <li key={unit.id}>
          <div
            className={cn(
              "hover:bg-muted flex items-center gap-1 rounded-md py-1 pr-1",
              selected === unit.id && "bg-primary/10 text-primary",
            )}
            style={{ paddingLeft: depth * 14 }}
          >
            {has ? (
              <button
                type="button"
                className="p-1"
                aria-label={(open ? "收起" : "展开") + unit.name}
                aria-expanded={open}
                onClick={() =>
                  setExpanded((current) => {
                    const next = new Set(current);
                    if (next.has(unit.id)) next.delete(unit.id);
                    else next.add(unit.id);
                    return next;
                  })
                }
              >
                {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              </button>
            ) : (
              <span className="w-[22px] shrink-0" />
            )}
            <button
              type="button"
              aria-pressed={selected === unit.id}
              className="flex min-w-0 flex-1 items-center gap-2 text-left text-sm"
              title={unit.name + " · " + unit.code}
              onClick={() => onSelect(unit.id)}
            >
              <Icon size={15} className="shrink-0" />
              <span className="truncate">
                {unit.name}
                {!unit.active ? "（停用）" : ""}
              </span>
            </button>
          </div>
          {open && has && <ul>{branch(unit.id, depth + 1)}</ul>}
        </li>
      );
    });
  }
  return (
    <aside
      aria-label="组织树"
      className="bg-card h-fit max-h-[65vh] min-w-0 overflow-auto rounded-xl border p-3"
    >
      <Input
        aria-label="搜索组织树"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="名称或编码"
      />
      <button
        type="button"
        className="my-2 text-sm font-medium"
        onClick={() => onSelect("")}
      >
        全部组织
      </button>
      {query.trim() && !matches.size ? (
        <p className="text-muted-foreground text-sm">未找到匹配组织</p>
      ) : (
        <ul>{branch("", 0)}</ul>
      )}
    </aside>
  );
}
