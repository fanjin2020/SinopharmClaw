"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  addDatabaseSource,
  DATABASE_SOURCE_QUERY_KEY,
  formatDatabaseSourceName,
  saveSystemDatabaseSource,
  type DatabaseConnection,
  type DatabaseSource,
  verifySystemDatabaseSource,
} from "@/core/data-sources/api";
import { useI18n } from "@/core/i18n/hooks";

export function DatabaseSourceDialog({
  systemSource,
}: {
  systemSource?: DatabaseSource;
}) {
  const { t } = useI18n();
  const copy = t.dataSources;
  const [open, setOpen] = useState(false);
  const [useSystem, setUseSystem] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const cache = useQueryClient();
  const verify = useMutation({
    mutationFn: verifySystemDatabaseSource,
    onMutate: () => setError(null),
    onSuccess: () => toast.success(copy.systemConnectionVerified),
    onError: (reason) =>
      setError(
        reason instanceof Error ? reason.message : copy.verificationFailed,
      ),
  });
  const connect = useMutation({
    mutationFn: (connection: DatabaseConnection | null) =>
      connection === null
        ? saveSystemDatabaseSource()
        : addDatabaseSource(connection),
    gcTime: 0,
  });
  const busy = verify.isPending || connect.isPending;
  const systemLabel = systemSource
    ? formatDatabaseSourceName(systemSource, copy.system)
    : copy.system;
  const fields = [
    { name: "name", label: copy.name, value: "" },
    { name: "host", label: copy.host, value: "" },
    { name: "port", label: copy.port, value: "5432", type: "number" },
    { name: "database", label: copy.database, value: "" },
    { name: "db_schema", label: copy.schema, value: "public" },
    {
      name: "organization_view",
      label: copy.organizationView,
      value: "hr_organization_units",
    },
    {
      name: "personnel_view",
      label: copy.personnelView,
      value: "hr_personnel_records",
    },
    { name: "username", label: copy.username, value: "" },
    { name: "password", label: copy.password, value: "", type: "password" },
  ];

  function changeOpen(next: boolean) {
    if (busy) return;
    if (!next) {
      connect.reset();
      verify.reset();
    }
    if (next) setUseSystem(true);
    setError(null);
    setOpen(next);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setError(null);
    const form = new FormData(event.currentTarget);
    const read = (key: string) => {
      const value = form.get(key);
      return typeof value === "string" ? value : "";
    };
    try {
      await connect.mutateAsync(
        useSystem
          ? null
          : {
              name: read("name"),
              host: read("host"),
              port: Number(read("port")),
              database: read("database"),
              db_schema: read("db_schema"),
              organization_view: read("organization_view"),
              personnel_view: read("personnel_view"),
              username: read("username"),
              password: read("password"),
              tls: form.has("tls"),
            },
      );
      await cache.invalidateQueries({ queryKey: DATABASE_SOURCE_QUERY_KEY });
      connect.reset();
      verify.reset();
      setOpen(false);
      toast.success(useSystem ? copy.systemConnectionSaved : copy.added);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : copy.addFailed);
    }
  }

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogTrigger asChild>
        <Button>{copy.addConnection}</Button>
      </DialogTrigger>
      <DialogContent
        className="flex max-h-[90dvh] flex-col sm:max-w-2xl"
        showCloseButton={!busy}
        aria-describedby={undefined}
      >
        <DialogHeader>
          <DialogTitle>{copy.addConnection}</DialogTitle>
        </DialogHeader>
        <form
          className="flex min-h-0 flex-col gap-4"
          onSubmit={(event) => void submit(event)}
        >
          <div className="min-h-0 space-y-4 overflow-y-auto p-1">
            <label className="block space-y-1 text-sm">
              <span>{copy.connectionType}</span>
              <select
                className="border-input bg-background block h-9 w-full rounded-md border px-3"
                value={useSystem ? "system" : "postgresql"}
                disabled={busy}
                onChange={(event) => {
                  connect.reset();
                  verify.reset();
                  setError(null);
                  setUseSystem(event.target.value === "system");
                }}
              >
                <option value="system">{systemLabel}</option>
                <option value="postgresql">PostgreSQL</option>
              </select>
            </label>
            {useSystem ? (
              <p className="text-muted-foreground text-sm">
                {copy.systemConnectionHint}
              </p>
            ) : (
              <>
                <div className="grid gap-3 sm:grid-cols-2">
                  {fields.map(({ name, label, value, type }) => (
                    <label key={name} className="space-y-1 text-sm">
                      <span>{label}</span>
                      <Input
                        name={name}
                        type={type ?? "text"}
                        defaultValue={value}
                        autoComplete={
                          type === "password" ? "new-password" : "off"
                        }
                        disabled={busy}
                        required
                      />
                    </label>
                  ))}
                </div>
                <label className="flex items-center gap-2 text-sm">
                  <input
                    name="tls"
                    type="checkbox"
                    defaultChecked
                    disabled={busy}
                  />
                  {copy.transportEncryption}
                </label>
              </>
            )}
            {error && (
              <p role="alert" className="text-destructive text-sm">
                {error}
              </p>
            )}
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() => changeOpen(false)}
            >
              {t.common.cancel}
            </Button>
            {useSystem && (
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => verify.mutate()}
              >
                {verify.isPending ? copy.verifying : copy.verifyConnection}
              </Button>
            )}
            <Button type="submit" disabled={busy}>
              {connect.isPending
                ? copy.verifying
                : useSystem
                  ? copy.saveConnection
                  : copy.verifyAndAdd}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
