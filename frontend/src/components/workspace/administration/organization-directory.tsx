"use client";

import { useQuery } from "@tanstack/react-query";
import { Plus, Search } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import {
  DIRECTORY_PAGE_SIZE,
  loadOrganizationDirectory,
  ORGANIZATION_QUERY_KEY,
  type OrganizationKind,
} from "@/core/organization/api";
import { useDirectory } from "@/core/organization/directory";

import { AdministrationHeading } from "./administration-heading";
import { CompanyTree } from "./company-tree";
import { OrganizationDeleteDialog } from "./organization-delete-dialog";
import { OrganizationImportDialog } from "./organization-import-dialog";
import {
  OrganizationRecordDialog,
  type OrganizationRecordAction,
} from "./organization-record-dialog";
import { TreeLayout } from "./tree-layout";

type DirectoryAction =
  | OrganizationRecordAction
  | { mode: "delete"; id: string; name: string };

export function OrganizationDirectory({ kind }: { kind: OrganizationKind }) {
  const { user } = useAuth();
  if (!user) return null;
  return <DirectoryContent key={kind} kind={kind} viewerId={user.id} />;
}

function DirectoryContent({
  kind,
  viewerId,
}: {
  kind: OrganizationKind;
  viewerId: string;
}) {
  const { t } = useI18n();
  const text = t.administration.directory;
  const organization = t.administration.organization;
  const records = t.administration.records;
  const isDepartment = kind === "department";
  const [draft, setDraft] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState<DirectoryAction | null>(null);
  const [result, setResult] = useState("");
  const directory = useQuery({
    queryKey: [
      ORGANIZATION_QUERY_KEY,
      viewerId,
      "directory",
      kind,
      search,
      offset,
    ],
    queryFn: ({ signal }) =>
      loadOrganizationDirectory(kind, search, offset, signal),
  });
  const tree = useDirectory(viewerId);
  const [selection, setSelection] = useState("");
  const units = tree.data?.units ?? [];
  const names = new Map(units.map((row) => [row.id, row.name]));
  const filtered = selection
    ? units.filter(
        (row) =>
          row.kind === kind &&
          (row.id === selection ||
            (isDepartment && row.company_id === selection) ||
            row.parent_id === selection) &&
          (!search || (row.name + row.code).includes(search)),
      )
    : null;
  const rows = filtered
    ? filtered.slice(offset, offset + DIRECTORY_PAGE_SIZE).map((row) => ({
        ...row,
        parent_name: names.get(row.parent_id ?? ""),
        company_name: names.get(row.company_id ?? ""),
      }))
    : (directory.data?.items ?? []);
  const next = filtered
    ? offset + DIRECTORY_PAGE_SIZE < filtered.length
      ? offset + DIRECTORY_PAGE_SIZE
      : null
    : (directory.data?.next_offset ?? null);

  return (
    <>
      <AdministrationHeading
        title={isDepartment ? text.departments : text.companies}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <OrganizationImportDialog viewerId={viewerId} />
            <Button onClick={() => setAction({ mode: "create" })}>
              <Plus aria-hidden />
              {records.add}
            </Button>
          </div>
        }
      />
      <TreeLayout
        tree={(close) => (
          <CompanyTree
            units={units}
            selected={selection}
            showDepartments={isDepartment}
            onSelect={(id) => {
              setSelection(id);
              setSearch("");
              setDraft("");
              setOffset(0);
              close();
            }}
          />
        )}
      >
        <div className="min-w-0 space-y-4">
          {tree.isError && <p role="alert">组织树暂时无法加载</p>}
          {selection && (
            <h3 className="font-semibold">{names.get(selection)}</h3>
          )}
          {result && (
            <p role="status" className="text-muted-foreground text-sm">
              {result}
            </p>
          )}
          <form
            className="flex max-w-md gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              setSearch(draft.trim());
              setOffset(0);
            }}
          >
            <Input
              type="search"
              value={draft}
              maxLength={255}
              aria-label={text.search}
              placeholder={text.search}
              onChange={(event) => setDraft(event.target.value)}
            />
            <Button type="submit" variant="outline">
              <Search aria-hidden />
              {records.search}
            </Button>
          </form>
          {directory.isPending ? (
            <p role="status" className="text-muted-foreground text-sm">
              {organization.loading}
            </p>
          ) : directory.isError ? (
            <div className="space-y-2">
              <p role="alert" className="text-destructive text-sm">
                {organization.failed}
              </p>
              <Button
                size="sm"
                variant="outline"
                onClick={() => void directory.refetch()}
              >
                {t.administration.reload}
              </Button>
            </div>
          ) : rows.length === 0 ? (
            <p className="text-muted-foreground text-sm">{text.empty}</p>
          ) : (
            <div className="overflow-x-auto rounded-lg border">
              <table className="w-full text-left text-sm">
                <thead className="bg-muted/50 text-muted-foreground">
                  <tr>
                    <th scope="col" className="px-4 py-3 font-medium">
                      {text.name}
                    </th>
                    <th scope="col" className="px-4 py-3 font-medium">
                      {text.code}
                    </th>
                    {isDepartment && (
                      <th scope="col" className="px-4 py-3 font-medium">
                        {text.company}
                      </th>
                    )}
                    <th scope="col" className="px-4 py-3 font-medium">
                      {isDepartment
                        ? text.parentDepartment
                        : text.parentCompany}
                    </th>
                    <th scope="col" className="px-4 py-3 font-medium">
                      {text.status}
                    </th>
                    <th scope="col" className="px-4 py-3 font-medium">
                      {records.actions}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.id} className="border-t">
                      <th scope="row" className="px-4 py-3 font-medium">
                        {row.name}
                      </th>
                      <td className="text-muted-foreground px-4 py-3 font-mono whitespace-nowrap">
                        {[row.code, row.set_id].filter(Boolean).join(" · ")}
                      </td>
                      {isDepartment && (
                        <td className="px-4 py-3">{row.company_name ?? "—"}</td>
                      )}
                      <td className="px-4 py-3">{row.parent_name ?? "—"}</td>
                      <td className="px-4 py-3">
                        <Badge variant={row.active ? "secondary" : "outline"}>
                          {row.active ? text.active : organization.inactive}
                        </Badge>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex gap-1 whitespace-nowrap">
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={`${records.view} ${row.name}`}
                            onClick={() =>
                              setAction({ mode: "view", id: row.id })
                            }
                          >
                            {records.view}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={`${records.edit} ${row.name}`}
                            onClick={() =>
                              setAction({ mode: "edit", id: row.id })
                            }
                          >
                            {records.edit}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="text-destructive"
                            aria-label={`${records.delete} ${row.name}`}
                            onClick={() =>
                              setAction({
                                mode: "delete",
                                id: row.id,
                                name: row.name,
                              })
                            }
                          >
                            {records.delete}
                          </Button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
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
                {text.previous}
              </Button>
              <span className="text-muted-foreground text-sm">
                {text.page.replace(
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
                {text.next}
              </Button>
            </div>
          )}
        </div>
      </TreeLayout>
      {action?.mode === "delete" && (
        <OrganizationDeleteDialog
          kind={kind}
          viewerId={viewerId}
          id={action.id}
          name={action.name}
          onClose={() => setAction(null)}
          onDeleted={() => {
            if (offset > 0 && directory.data?.items.length === 1)
              setOffset(offset - DIRECTORY_PAGE_SIZE);
            setSelection("");
            setOffset(0);
            setResult(records.deleted);
            setAction(null);
          }}
        />
      )}
      {action && action.mode !== "delete" && (
        <OrganizationRecordDialog
          kind={kind}
          viewerId={viewerId}
          action={action}
          onClose={() => setAction(null)}
          onSaved={() => {
            setResult(records.saved);
            setAction(null);
          }}
        />
      )}
    </>
  );
}
