"use client";

import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Plus, Search, UsersRound } from "lucide-react";
import { useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import { canManageWorkspace } from "@/core/auth/workspace-administration";
import { useI18n } from "@/core/i18n/hooks";
import {
  DIRECTORY_PAGE_SIZE,
  ORGANIZATION_QUERY_KEY,
} from "@/core/organization/api";
import {
  loadEmployeeDepartments,
  loadEmployees,
  type EmployeeRecord,
} from "@/core/organization/employees";

import { AdministrationHeading } from "./administration-heading";
import { CompanyTree } from "./company-tree";
import { EmployeeDialog, type EmployeeAction } from "./employee-dialog";
import { TreeLayout } from "./tree-layout";

export function EmployeeManagement() {
  const { user } = useAuth();
  if (user?.system_role !== "admin" || !canManageWorkspace(user)) return null;
  return <EmployeeDirectory key={user.id} viewerId={user.id} />;
}

function EmployeeDirectory({ viewerId }: { viewerId: string }) {
  const { t } = useI18n();
  const { employees: text, directory, records } = t.administration;
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [selection, setSelection] = useState("");
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState<EmployeeAction | null>(null);
  const [result, setResult] = useState("");
  const client = useQueryClient();
  const prefix = [ORGANIZATION_QUERY_KEY, viewerId, "employees"];
  const [treeSearch, setTreeSearch] = useState("");
  const [parent, setParent] = useState("");
  const tree = useInfiniteQuery({
    queryKey: [
      ORGANIZATION_QUERY_KEY,
      viewerId,
      "employee-departments",
      treeSearch,
      parent,
    ],
    initialPageParam: 0,
    queryFn: ({ signal, pageParam }) =>
      loadEmployeeDepartments(signal, pageParam, treeSearch, parent),
    getNextPageParam: (rows, _pages, offset) =>
      rows.length < 200 ? undefined : offset + 200,
    retry: false,
  });
  const page = useQuery({
    queryKey: [...prefix, selection, query, offset],
    queryFn: ({ signal }) => loadEmployees(query, selection, offset, signal),
    gcTime: 0,
    retry: false,
  });
  const { units, available } = useMemo(() => {
    const departments = [
      ...new Map(
        (tree.data?.pages.flat() ?? []).map((x) => [x.id, x]),
      ).values(),
    ];
    // 同名部门可能挂在不同的法人下，树节点只补充显示名称，筛选仍使用部门 ID。
    const counts = new Map<string, number>();
    for (const item of departments)
      counts.set(item.name, (counts.get(item.name) ?? 0) + 1);
    const units = departments.map((item) =>
      counts.get(item.name) === 1
        ? item
        : {
            ...item,
            name: item.name + " · " + item.company_name + " · " + item.code,
          },
    );
    return {
      units,
      available: departments.filter(
        (item) => item.active && item.company_active,
      ),
    };
  }, [tree.data]);
  const selected = units.find((unit) => unit.id === selection);
  const rows = page.data?.items ?? [];
  const next = page.data?.next_offset ?? null;

  function complete(saved?: EmployeeRecord) {
    const removed = action?.mode === "delete";
    if (removed && rows.length === 1 && offset > 0)
      setOffset(offset - DIRECTORY_PAGE_SIZE);
    const moved = saved && selection && selection !== saved.department_id;
    if (moved) setSelection(saved.department_id);
    if (action?.mode === "add" || moved) {
      setOffset(0);
      setQuery("");
      setDraft("");
    }
    setResult(removed ? text.deleted : text.saved);
    setAction(null);
    void client.invalidateQueries({ queryKey: prefix });
  }

  return (
    <>
      <AdministrationHeading
        title={text.title}
        description={text.description}
        actions={
          <Button
            disabled={!available.length}
            onClick={() => setAction({ mode: "add", departmentId: selection })}
          >
            <Plus aria-hidden />
            {text.add}
          </Button>
        }
      />
      <TreeLayout
        tree={(close) => (
          <div className="space-y-2">
            <form
              className="flex gap-1"
              onSubmit={(e) => {
                e.preventDefault();
                const value = new FormData(e.currentTarget).get("term");
                setTreeSearch(typeof value === "string" ? value.trim() : "");
                setParent("");
                setSelection("");
                setOffset(0);
              }}
            >
              <Input
                aria-label="全库部门名称或编码"
                placeholder="全库部门名称或编码"
                name="term"
                maxLength={128}
                type="search"
              />
              <Button variant="outline" type="submit">
                检索
              </Button>
            </form>
            {selection && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setParent(selection);
                  setTreeSearch("");
                  setSelection("");
                  setOffset(0);
                }}
              >
                查看直属下级
              </Button>
            )}
            {(parent || treeSearch) && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setParent("");
                  setTreeSearch("");
                  setSelection("");
                  setOffset(0);
                }}
              >
                返回全部部门
              </Button>
            )}
            <CompanyTree
              key={treeSearch + parent}
              units={units}
              selected={selection}
              onSelect={(id) => {
                setSelection(id);
                setOffset(0);
                setResult("");
                close();
              }}
            />
            {tree.hasNextPage && (
              <Button
                size="sm"
                variant="outline"
                disabled={tree.isFetching}
                onClick={() => void tree.fetchNextPage()}
              >
                加载更多部门
              </Button>
            )}
          </div>
        )}
      >
        <div className="space-y-4">
          <form
            className="flex max-w-lg gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              setQuery(draft.trim());
              setOffset(0);
              setResult("");
            }}
          >
            <Input
              aria-label={text.search}
              placeholder={text.search}
              type="search"
              maxLength={128}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
            />
            <Button variant="outline" type="submit">
              <Search aria-hidden />
              {records.search}
            </Button>
          </form>
          {selected && (
            <p className="text-muted-foreground text-sm">
              {selected.company_name} / {selected.name} · {text.direct}
            </p>
          )}
          {result && (
            <p role="status" className="text-sm">
              {result}
            </p>
          )}
          {tree.isSuccess && !available.length && (
            <p className="text-muted-foreground text-sm">
              {text.noDepartments}
            </p>
          )}
          {page.isError || tree.isError ? (
            <div className="space-y-3">
              <p role="alert" className="text-destructive text-sm">
                {tree.isError
                  ? t.administration.organization.failed
                  : text.loadFailed}
              </p>
              <Button
                variant="outline"
                onClick={() => {
                  void tree.refetch();
                  void page.refetch();
                }}
              >
                {t.administration.reload}
              </Button>
            </div>
          ) : page.isPending || tree.isPending ? (
            <p role="status">{t.common.loading}</p>
          ) : rows.length ? (
            <EmployeeTable rows={rows} onAction={setAction} />
          ) : (
            <div className="text-muted-foreground flex min-h-48 flex-col items-center justify-center gap-3 rounded-xl border border-dashed text-sm">
              <UsersRound className="size-8" aria-hidden />
              {selection || query || offset ? text.noMatches : text.empty}
            </div>
          )}
          {(offset > 0 || next !== null) && (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={offset === 0}
                onClick={() => setOffset(offset - DIRECTORY_PAGE_SIZE)}
              >
                {directory.previous}
              </Button>
              <span className="text-muted-foreground text-sm">
                {directory.page.replace(
                  "{page}",
                  String(offset / DIRECTORY_PAGE_SIZE + 1),
                )}
              </span>
              <Button
                size="sm"
                variant="outline"
                disabled={next === null}
                onClick={() => next !== null && setOffset(next)}
              >
                {directory.next}
              </Button>
            </div>
          )}
        </div>
      </TreeLayout>
      {action && (
        <EmployeeDialog
          action={action}
          departments={available}
          viewerId={viewerId}
          onClose={() => {
            setAction(null);
            void page.refetch();
          }}
          onComplete={complete}
        />
      )}
    </>
  );
}

function EmployeeTable({
  rows,
  onAction,
}: {
  rows: EmployeeRecord[];
  onAction: (action: EmployeeAction) => void;
}) {
  const { t } = useI18n();
  const { employees: text, records } = t.administration;
  return (
    <div className="overflow-x-auto rounded-xl border">
      <table className="w-full text-left text-sm">
        <thead className="bg-muted/50 text-muted-foreground max-md:sr-only">
          <tr>
            {[
              text.name + " / " + text.employee_no,
              text.company + " / " + text.department,
              text.position,
              text.contacts,
              records.actions,
            ].map((label) => (
              <th
                key={label}
                scope="col"
                className="px-3 py-3 font-medium whitespace-nowrap"
              >
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y max-md:block">
          {rows.map((row) => (
            <tr
              key={row.id}
              className="max-md:grid max-md:gap-2 max-md:p-4 md:[&>td]:px-3 md:[&>td]:py-3"
            >
              <td className="font-medium break-all md:min-w-24">
                {row.name}
                <div className="text-muted-foreground text-xs font-normal">
                  {row.employee_no}
                </div>
              </td>
              <td className="break-words md:min-w-32">
                {row.company_name}
                <div className="text-muted-foreground text-xs">
                  {row.department_name}
                </div>
              </td>
              <td className="break-words md:min-w-20">{row.position ?? "—"}</td>
              <td className="break-all md:min-w-36">
                {row.mobile ?? "—"}
                <div className="text-muted-foreground text-xs">
                  {row.email ?? "—"}
                </div>
              </td>
              <td>
                <div className="flex flex-wrap gap-1 md:flex-nowrap">
                  {(["view", "edit", "delete"] as const).map((mode) => (
                    <Button
                      key={mode}
                      size="sm"
                      variant="ghost"
                      className={
                        mode === "delete" ? "text-destructive" : undefined
                      }
                      onClick={() => onAction({ mode, row })}
                    >
                      {records[mode]}
                    </Button>
                  ))}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
