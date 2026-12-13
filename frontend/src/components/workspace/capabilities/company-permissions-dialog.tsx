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
import { loadAdminUsers } from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  loadCompanyGrants,
  loadGrantCompanies,
  saveCompanyGrants,
  type CompanyGrant,
} from "@/core/data-sources/api";
import { useI18n } from "@/core/i18n/hooks";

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
  const accounts = useQuery({
    queryKey: ["admin-users", user?.id],
    queryFn: ({ signal }) => loadAdminUsers(signal),
  });
  return (
    <>
      <label className="space-y-1 text-sm">
        <span>{t.dataSources.selectAccount}</span>
        <select
          className="border-input bg-background h-9 w-full rounded-md border px-2"
          value={accountId}
          onChange={(event) => setAccountId(event.target.value)}
        >
          <option value="">{t.dataSources.selectAccount}</option>
          {accounts.data?.map((account) => (
            <option key={account.id} value={account.id}>
              {account.email}
            </option>
          ))}
        </select>
      </label>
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
  const [filter, setFilter] = useState("");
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
    mutationFn: (next: CompanyGrant[]) => saveCompanyGrants(accountId, next),
    onSuccess: (next) => {
      cache.setQueryData(queryKey, next);
      void cache.invalidateQueries({ queryKey: ["agents"] });
      void cache.invalidateQueries({ queryKey: ["organization"] });
      setEdits(null);
      toast.success(t.dataSources.grantsSaved);
    },
  });
  const selected = edits ?? grants.data ?? [];
  const valueByCompany = new Map(
    selected.map((grant) => [grant.company_unit_id, grant]),
  );
  const needle = filter.trim().toLowerCase();
  const visible = companies.data?.filter(({ code, name }) =>
    `${name} ${code}`.toLowerCase().includes(needle),
  );
  // 刷新失败时查询缓存可能仍持有旧权限。数据核实前不允许用旧名单覆盖线上授权。
  const busy =
    !companies.data ||
    !grants.data ||
    companies.isError ||
    grants.isError ||
    companies.isFetching ||
    grants.isFetching ||
    save.isPending;

  function changeGrant(id: string, selected: boolean, descendants = false) {
    const updated = new Map(valueByCompany);
    if (selected)
      updated.set(id, {
        company_unit_id: id,
        include_descendants: descendants,
      });
    else updated.delete(id);
    setEdits([...updated.values()]);
  }

  return (
    <div className="flex min-h-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Input
          aria-label={t.dataSources.searchCompanies}
          placeholder={t.dataSources.searchCompanies}
          className="min-w-52 flex-1"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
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
        {visible?.map((company) => {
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
                  disabled={busy}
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
              )}
            </div>
          );
        })}
        {visible?.length === 0 && (
          <p className="text-muted-foreground px-3 py-2 text-sm">
            {t.dataSources.noCompanyResults}
          </p>
        )}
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
