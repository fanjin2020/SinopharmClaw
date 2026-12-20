"use client";

import { useQuery } from "@tanstack/react-query";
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
import { Input } from "@/components/ui/input";
import { GatewayApiError } from "@/core/api/errors";
import { useI18n } from "@/core/i18n/hooks";
import { ORGANIZATION_QUERY_KEY } from "@/core/organization/api";
import {
  deleteEmployee,
  loadEmployee,
  saveEmployee,
  type EmployeeDepartment,
  type EmployeeForm,
  type EmployeeRecord,
} from "@/core/organization/employees";

export type EmployeeAction =
  | { mode: "add"; departmentId: string }
  | { mode: "view" | "edit" | "delete"; row: EmployeeRecord };

function EmployeeDetails({ row }: { row: EmployeeRecord }) {
  const { t } = useI18n();
  const text = t.administration.employees;
  const fields = [
    [text.employee_no, row.employee_no],
    [text.name, row.name],
    [text.company, row.company_name + " · " + row.company_code],
    [text.department, row.department_name + " · " + row.department_code],
    [text.companyId, row.company_id],
    [text.departmentId, row.department_id],
    [text.position, row.position],
    [text.mobile, row.mobile],
    [text.email, row.email],
  ];
  return (
    <dl className="grid gap-4 sm:grid-cols-2">
      {fields.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-muted-foreground text-xs">{label}</dt>
          <dd className="mt-1 text-sm break-all">{value ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

function EmployeeFields({
  current,
  initialDepartment,
  departments,
  pending,
  onSave,
  onCancel,
}: {
  current?: EmployeeRecord;
  initialDepartment: string;
  departments: EmployeeDepartment[];
  pending: boolean;
  onSave: (values: EmployeeForm) => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const text = t.administration.employees;
  const [selected, setSelected] = useState(initialDepartment);
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");
  const department = departments.find((d) => d.id === selected);
  const filter = search.trim().toLowerCase();
  const options = filter
    ? departments.filter((d) =>
        [d.name, d.code, d.company_name, d.company_code].some((value) =>
          value.toLowerCase().includes(filter),
        ),
      )
    : departments;

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (name: string) => {
      const item = data.get(name);
      return typeof item === "string" ? item.trim() : "";
    };
    const mobile = value("mobile").replace(/[ -]/g, "");
    const email = value("email");
    if (!department || !value("employee_no") || !value("name"))
      return setError(text.invalid);
    if (value("mobile") && !/^\+?[0-9]{7,15}$/.test(mobile))
      return setError(text.invalidMobile);
    if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email))
      return setError(text.invalidEmail);
    setError("");
    onSave({
      employee_no: value("employee_no"),
      name: value("name"),
      position: value("position") || null,
      department_id: department.id,
      company_id: department.company_id,
      mobile: mobile || null,
      email: email || null,
    });
  }

  function field(
    name: "employee_no" | "name" | "position" | "mobile" | "email",
    maxLength: number,
    type = "text",
  ) {
    const required = name === "employee_no" || name === "name";
    return (
      <label className="grid min-w-0 gap-1.5">
        <span>
          {text[name]}
          {required && " *"}
        </span>
        <Input
          name={name}
          type={type}
          required={required}
          defaultValue={current?.[name] ?? ""}
          maxLength={maxLength}
        />
      </label>
    );
  }

  return (
    <form
      autoComplete="off"
      className="space-y-5"
      onSubmit={submit}
      onChange={() => setError("")}
    >
      <fieldset
        disabled={pending}
        className="grid min-w-0 gap-4 text-sm sm:grid-cols-2"
      >
        {field("employee_no", 64)}
        {field("name", 128)}
        {departments.length > 12 && (
          <Input
            type="search"
            className="sm:col-span-2"
            aria-label={text.departmentSearch}
            placeholder={text.departmentSearch}
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setSelected("");
            }}
          />
        )}
        <label className="grid min-w-0 gap-1.5 sm:col-span-2">
          <span>{text.department} *</span>
          <select
            required
            className="border-input bg-background h-10 w-full min-w-0 truncate rounded-md border px-3"
            value={department?.id ?? ""}
            onChange={(event) => setSelected(event.target.value)}
          >
            <option value="">
              {options.length ? text.choose : t.administration.directory.empty}
            </option>
            {options.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} · {d.code} · {d.company_name} ({d.company_code})
                {d.set_id ? " · " + d.set_id : ""}
              </option>
            ))}
          </select>
        </label>
        <div className="grid min-w-0 gap-1.5">
          <span>{text.company}</span>
          <output
            aria-label={text.company}
            className="bg-muted flex min-h-9 items-center rounded-md px-3 py-1.5 break-all"
          >
            {department
              ? department.company_name + " · " + department.company_code
              : "—"}
          </output>
        </div>
        {field("position", 128)}
        {field("mobile", 32, "tel")}
        {field("email", 254, "email")}
      </fieldset>
      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button
          type="button"
          variant="outline"
          disabled={pending}
          onClick={onCancel}
        >
          {t.common.cancel}
        </Button>
        <Button type="submit" disabled={pending || !department}>
          {pending ? t.common.loading : t.common.save}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function EmployeeDialog({
  action,
  departments,
  viewerId,
  onClose,
  onComplete,
}: {
  action: EmployeeAction;
  departments: EmployeeDepartment[];
  viewerId: string;
  onClose: () => void;
  onComplete: (saved?: EmployeeRecord) => void;
}) {
  const { t } = useI18n();
  const text = t.administration.employees;
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const id = action.mode === "add" ? "" : action.row.id;
  const details = useQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "employee", id],
    queryFn: ({ signal }) => loadEmployee(id, signal),
    enabled: action.mode === "edit" || action.mode === "view",
    // 编辑期间不自动替换版本号，关闭弹窗即释放详情。
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });

  async function commit(operation: () => Promise<EmployeeRecord | void>) {
    if (pending) return;
    setPending(true);
    setError("");
    try {
      const saved = await operation();
      onComplete(saved ?? undefined);
    } catch (failure) {
      setError(
        failure instanceof GatewayApiError && failure.code !== "invalid_request"
          ? failure.message
          : text.failed,
      );
      setPending(false);
    }
  }

  function renderBody() {
    if (action.mode === "delete") {
      return (
        <DialogFooter>
          <Button variant="outline" disabled={pending} onClick={onClose}>
            {t.common.cancel}
          </Button>
          <Button
            variant="destructive"
            disabled={pending}
            onClick={() => void commit(() => deleteEmployee(action.row))}
          >
            {pending ? t.common.loading : text.confirmDelete}
          </Button>
        </DialogFooter>
      );
    }

    if (action.mode !== "add") {
      if (details.isPending) return <p role="status">{t.common.loading}</p>;
      if (details.isError)
        return (
          <div className="space-y-2">
            <p role="alert">{text.loadFailed}</p>
            <Button variant="outline" onClick={() => void details.refetch()}>
              {t.administration.reload}
            </Button>
            <Button variant="ghost" onClick={onClose}>
              {t.common.close}
            </Button>
          </div>
        );
      if (action.mode === "view")
        return (
          <>
            <EmployeeDetails row={details.data} />
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>
                {t.common.close}
              </Button>
            </DialogFooter>
          </>
        );
    }
    const current = action.mode === "edit" ? details.data : undefined;
    return (
      <EmployeeFields
        current={current}
        initialDepartment={
          action.mode === "add"
            ? action.departmentId
            : (current?.department_id ?? "")
        }
        departments={departments}
        pending={pending}
        onCancel={onClose}
        onSave={(form) => void commit(() => saveEmployee(form, current))}
      />
    );
  }

  const editing = action.mode === "add" || action.mode === "edit";
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent
        className="max-h-[90dvh] min-w-0 grid-cols-[minmax(0,1fr)] overflow-y-auto sm:max-w-xl"
        showCloseButton={!pending && action.mode !== "view"}
      >
        <DialogHeader>
          <DialogTitle>{text[action.mode]}</DialogTitle>
          <DialogDescription className="break-words">
            {action.mode === "delete"
              ? text.deleteHint.replace(
                  "{name}",
                  action.row.name + " · " + action.row.employee_no,
                )
              : editing
                ? text.formHint
                : text.description}
          </DialogDescription>
        </DialogHeader>
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        {renderBody()}
      </DialogContent>
    </Dialog>
  );
}
