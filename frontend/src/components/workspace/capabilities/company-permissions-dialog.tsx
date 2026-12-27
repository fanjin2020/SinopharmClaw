"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  loadCompanyGrants,
  loadGrantCompanies,
  saveCompanyGrants,
  type CompanyGrant,
} from "@/core/data-sources/api";
import { useI18n } from "@/core/i18n/hooks";
import { useAccountSearch } from "@/core/organization/audience";

import { CompanyTree } from "../administration/company-tree";

export function CompanyPermissionsDialog() {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline">{t.dataSources.accountPermissions}</Button>
      </DialogTrigger>
      <DialogContent className="flex max-h-[90dvh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{t.dataSources.accountPermissions}</DialogTitle>
          <DialogDescription>{t.dataSources.grantsHint}</DialogDescription>
        </DialogHeader>
        {open && <AccountSelector />}
      </DialogContent>
    </Dialog>
  );
}

function AccountSelector() {
  const { t } = useI18n();
  const { user } = useAuth();
  const [accountId, setAccountId] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const accounts = useAccountSearch(user?.id, { q, offset });
  return (
    <>
      <Input
        type="search"
        maxLength={100}
        aria-label="搜索邮箱、姓名或工号"
        placeholder="搜索邮箱、姓名或工号"
        value={q}
        onChange={(event) => {
          setQ(event.target.value);
          setOffset(0);
          setAccountId("");
        }}
      />
      <label className="space-y-1 text-sm">
        <span>{t.dataSources.selectAccount}</span>
        <select
          className="border-input bg-background h-9 w-full rounded-md border px-2"
          value={accountId}
          onChange={(event) => setAccountId(event.target.value)}
        >
          <option value="">{t.dataSources.selectAccount}</option>
          {accounts.data?.items.map((account) => (
            <option key={account.id} value={account.id}>
              {account.email}
            </option>
          ))}
        </select>
      </label>
      {(offset > 0 || accounts.data?.has_more) && (
        <div className="flex gap-2">
          <Button
            variant="outline"
            disabled={!offset}
            onClick={() => {
              setOffset(offset - 50);
              setAccountId("");
            }}
          >
            上一页
          </Button>
          <Button
            variant="outline"
            disabled={!accounts.data?.has_more}
            onClick={() => {
              setOffset(offset + 50);
              setAccountId("");
            }}
          >
            下一页
          </Button>
        </div>
      )}
      {accounts.error && (
        <p role="alert" className="text-destructive text-sm">
          {t.dataSources.loadFailed}
        </p>
      )}
      {accountId && (
        <CompanyGrantEditor key={accountId} accountId={accountId} />
      )}
    </>
  );
}

function CompanyGrantEditor({ accountId }: { accountId: string }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const cache = useQueryClient();
  const [revision, setRevision] = useState<number>();
  const [edits, setEdits] = useState<CompanyGrant[] | null>(null);
  const queryKey = ["hr-company-grants", user?.id, accountId];
  const companies = useQuery({
    queryKey: ["hr-authorizable-companies", user?.id],
    queryFn: ({ signal }) => loadGrantCompanies(signal),
  });
  const grants = useQuery({
    queryKey,
    queryFn: ({ signal }) => loadCompanyGrants(accountId, signal),
    refetchOnMount: "always",
  });
  const save = useMutation({
    mutationFn: (next: CompanyGrant[]) =>
      saveCompanyGrants(accountId, next, revision),
    onSuccess: (next) => {
      cache.setQueryData(queryKey, next);
      void cache.invalidateQueries({ queryKey: ["agents"] });
      void cache.invalidateQueries({ queryKey: ["organization"] });
      setEdits(null);
      toast.success(t.dataSources.grantsSaved);
    },
  });
  const selected = edits ?? grants.data?.grants ?? [];
  const valueByCompany = new Map(
    selected.map((grant) => [grant.company_unit_id, grant]),
  );
  const units = (companies.data ?? []).map((unit) => ({
    ...unit,
    kind: "department" as const,
    company_id: null,
    set_id: null,
    parent_id: unit.parent_id ?? null,
  }));
  // 刷新失败时查询缓存可能仍持有旧权限。数据核实前不允许用旧名单覆盖线上授权。
  const busy =
    !companies.data ||
    !grants.data ||
    companies.isError ||
    grants.isError ||
    companies.isFetching ||
    grants.isFetching ||
    save.isPending;

  function changeGrant(
    id: string,
    selected: boolean,
    descendants = false,
    until?: string | null,
  ) {
    // 第一次编辑时固定版本，后台刷新不能把旧草稿伪装成新授权。
    if (!edits) setRevision(grants.data?.revision);
    const updated = new Map(valueByCompany);
    if (selected)
      updated.set(id, {
        company_unit_id: id,
        include_descendants: descendants,
        valid_until:
          until === undefined ? valueByCompany.get(id)?.valid_until : until,
      });
    else updated.delete(id);
    setEdits([...updated.values()]);
  }

  return (
    <div className="flex min-h-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-muted-foreground text-sm">
          {t.dataSources.chosenCompanies.replace(
            "{count}",
            String(selected.length),
          )}
        </span>
      </div>
      {(companies.isError || grants.isError) && (
        <p role="alert" className="text-destructive text-sm">
          {t.dataSources.loadFailed}
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={companies.isFetching || grants.isFetching}
            onClick={() => {
              setEdits(null);
              void companies.refetch();
              void grants.refetch();
            }}
          >
            {t.administration.reload}
          </Button>
        </p>
      )}
      {save.error && (
        <p role="alert" className="text-destructive text-sm">
          {save.error instanceof Error
            ? save.error.message
            : t.dataSources.grantsSaveFailed}
        </p>
      )}
      <div className="max-h-[44dvh] min-h-32 overflow-y-auto rounded-md border">
        <CompanyTree
          units={units}
          selected=""
          onSelect={() => undefined}
          renderNode={(company) => {
            const granted = valueByCompany.get(company.id);
            return (
              <div
                key={company.id}
                className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2 last:border-b-0"
              >
                <label className="flex min-w-0 items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={!!granted}
                    disabled={busy || (!company.active && !granted)}
                    onChange={(event) =>
                      changeGrant(company.id, event.target.checked)
                    }
                  />
                  <span className="wrap-break-word">
                    {company.code} · {company.name}
                    {company.active ? "" : ` · ${t.dataSources.inactive}`}
                  </span>
                </label>
                {granted && (
                  <>
                    <label className="text-muted-foreground flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={granted.include_descendants}
                        disabled={busy}
                        onChange={(event) =>
                          changeGrant(company.id, true, event.target.checked)
                        }
                      />
                      {t.dataSources.includeDescendants}
                    </label>
                    <input
                      type="date"
                      aria-label={company.name + " 授权截止日"}
                      disabled={busy}
                      className="bg-background rounded border px-1 py-0.5 text-sm"
                      value={granted.valid_until ?? ""}
                      onChange={(e) =>
                        changeGrant(
                          company.id,
                          true,
                          granted.include_descendants,
                          e.target.value || null,
                        )
                      }
                    />
                  </>
                )}
              </div>
            );
          }}
        />
      </div>
      <DialogFooter>
        <Button
          disabled={!edits || busy}
          onClick={() => edits && save.mutate(edits)}
        >
          {t.common.save}
        </Button>
      </DialogFooter>
    </div>
  );
}
