"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { GatewayApiError } from "@/core/api/errors";
import { useI18n } from "@/core/i18n/hooks";
import {
  loadOrganizationFields,
  loadOrganizationRecord,
  ORGANIZATION_QUERY_KEY,
  saveOrganizationRecord,
  type OrganizationKind,
  type OrganizationRecord,
  type OrganizationSourceField,
} from "@/core/organization/api";
import { directoryApi } from "@/core/organization/directory";

import { OrganizationRecordFields } from "./organization-record-fields";

export type OrganizationRecordAction =
  | { mode: "create" }
  | { mode: "view" | "edit"; id: string };

export function OrganizationRecordDialog({
  action,
  kind,
  viewerId,
  onClose,
  onSaved,
}: {
  action: OrganizationRecordAction;
  kind: OrganizationKind;
  viewerId: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useI18n();
  const text = t.administration.records;
  const id = action.mode === "create" ? undefined : action.id;
  const [pending, setPending] = useState(false);
  const fields = useQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "fields", kind],
    queryFn: ({ signal }) => loadOrganizationFields(kind, signal),
  });
  const record = useQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "record", kind, id],
    queryFn: ({ signal }) =>
      id ? loadOrganizationRecord(kind, id, signal) : null,
    enabled: id !== undefined,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });
  const modeLabel = action.mode === "create" ? text.add : text[action.mode];
  // 只在首次打开时等待服务器返回，后续后台刷新不能覆盖用户正在编辑的草稿。
  const loading =
    fields.isPending ||
    (id !== undefined && (record.isPending || !record.isFetchedAfterMount));
  const failure = fields.error ?? record.error;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] flex-col overflow-hidden sm:max-w-3xl"
        showCloseButton={!pending}
      >
        <DialogHeader className="shrink-0">
          <DialogTitle>
            {text.title
              .replace("{action}", modeLabel)
              .replace("{kind}", text[kind])}
          </DialogTitle>
          <DialogDescription>{text.sourceFields}</DialogDescription>
        </DialogHeader>
        {loading ? (
          <p role="status" className="text-muted-foreground">
            {t.administration.organization.loading}
          </p>
        ) : failure ? (
          <div className="space-y-2">
            <p role="alert" className="text-destructive text-sm">
              {failure instanceof GatewayApiError
                ? failure.message
                : text.failed}
            </p>
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                void fields.refetch();
                if (id) void record.refetch();
              }}
            >
              {t.administration.reload}
            </Button>
          </div>
        ) : fields.data && (!id || record.data) ? (
          <RecordForm
            kind={kind}
            action={action}
            viewerId={viewerId}
            fields={fields.data}
            record={record.data ?? null}
            pending={pending}
            setPending={setPending}
            onClose={onClose}
            onSaved={onSaved}
          />
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function RecordForm({
  kind,
  action,
  viewerId,
  fields,
  record,
  pending,
  setPending,
  onClose,
  onSaved,
}: {
  kind: OrganizationKind;
  action: OrganizationRecordAction;
  viewerId: string;
  fields: OrganizationSourceField[];
  record: OrganizationRecord | null;
  pending: boolean;
  setPending: (pending: boolean) => void;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useI18n();
  const text = t.administration.records;
  const client = useQueryClient();
  const [initial] = useState<Record<string, string>>(() =>
    record
      ? Object.fromEntries(
          Object.entries(record.fields).map(([name, value]) => [
            name,
            String(value ?? ""),
          ]),
        )
      : { eff_status: "A" },
  );
  const [values, setValues] = useState(initial);
  const [error, setError] = useState("");
  const changed = fields.some(
    (field) => (values[field.name] ?? "") !== (initial[field.name] ?? ""),
  );
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || action.mode === "view") return;
    const payload = Object.fromEntries(
      fields
        .filter(({ name }) =>
          action.mode === "create"
            ? Boolean(values[name])
            : (values[name] ?? "") !== (initial[name] ?? ""),
        )
        .map(({ name }) => [
          name,
          values[name] === "" ? null : (values[name] ?? null),
        ]),
    );
    setPending(true);
    setError("");
    try {
      if (
        kind === "department" &&
        action.mode === "edit" &&
        ("parent_node_name" in payload || "eff_status" in payload)
      ) {
        const params = new URLSearchParams({
          parent: values.parent_node_name ?? "",
          active: String(values.eff_status === "A"),
        });
        const impact = await directoryApi<{
          companies: number;
          accounts: number;
          direct: number;
          added: number;
          removed: number;
        }>("organization-impact/" + action.id + "?" + params.toString());
        if (
          !window.confirm(
            `涉及 ${impact.companies} 个部门节点、${impact.accounts} 个已绑定账号，${impact.direct} 个账号在此范围有直接授权。按上级继承路径估计，新增涉及 ${impact.added} 个账号，移除涉及 ${impact.removed} 个账号。其他授权可能重叠，确认保存？`,
          )
        )
          return;
      }
      await saveOrganizationRecord(
        kind,
        payload,
        action.mode === "edit" ? action.id : undefined,
      );
      void client.invalidateQueries({
        queryKey: [ORGANIZATION_QUERY_KEY, viewerId],
      });
      onSaved();
    } catch (failure) {
      setError(
        failure instanceof GatewayApiError && failure.code !== "invalid_request"
          ? failure.message
          : text.failed,
      );
    } finally {
      setPending(false);
    }
  }
  return (
    <form onSubmit={submit} className="flex min-h-0 flex-col gap-4">
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-1">
        <fieldset disabled={pending} className="min-w-0">
          <OrganizationRecordFields
            fields={fields}
            values={values}
            isEditing={action.mode === "edit"}
            readOnly={action.mode === "view"}
            onChange={(name, value) =>
              setValues((previous) => ({ ...previous, [name]: value }))
            }
          />
        </fieldset>
      </div>
      {error && (
        <p role="alert" className="text-destructive shrink-0 text-sm">
          {error}
        </p>
      )}
      <DialogFooter className="shrink-0">
        <Button
          type="button"
          variant="outline"
          disabled={pending}
          onClick={onClose}
        >
          {action.mode === "view" ? t.common.close : t.common.cancel}
        </Button>
        {action.mode !== "view" && (
          <Button
            type="submit"
            disabled={pending || (action.mode === "edit" && !changed)}
          >
            {pending ? t.common.loading : t.common.save}
          </Button>
        )}
      </DialogFooter>
    </form>
  );
}
