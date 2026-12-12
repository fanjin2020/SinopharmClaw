"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import { useId, useRef, useState } from "react";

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
import { GatewayApiError } from "@/core/api/errors";
import { useI18n } from "@/core/i18n/hooks";
import {
  importOrganization,
  organizationImportSchema,
  ORGANIZATION_QUERY_KEY,
} from "@/core/organization/api";

export function OrganizationImportDialog({ viewerId }: { viewerId: string }) {
  const { t } = useI18n();
  const text = t.administration.importOrganization;
  const client = useQueryClient();
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || pending) return;
    setPending(true);
    setError("");
    setMessage("");
    try {
      // 解析结果只用于校验结构。原文直传，避免大整数来源标识经 JavaScript 数值转换丢失精度。
      const source = await file.text();
      const parsed = organizationImportSchema.safeParse(JSON.parse(source));
      if (!parsed.success) {
        setError(text.invalidFile);
        return;
      }
      const result = await importOrganization(source);
      setMessage(
        text.completed
          .replace("{companies}", String(result.companies))
          .replace("{departments}", String(result.departments)),
      );
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
      void client.invalidateQueries({
        queryKey: [ORGANIZATION_QUERY_KEY, viewerId],
      });
    } catch (failure) {
      if (failure instanceof SyntaxError) setError(text.invalidFile);
      else if (
        failure instanceof GatewayApiError &&
        failure.code !== "invalid_request"
      )
        setError(failure.message);
      else setError(text.failed);
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (pending) return;
        setOpen(next);
        if (!next) {
          setFile(null);
          setError("");
          setMessage("");
        }
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline">
          <Upload aria-hidden />
          {text.title}
        </Button>
      </DialogTrigger>
      <DialogContent showCloseButton={!pending}>
        <DialogHeader>
          <DialogTitle>{text.title}</DialogTitle>
          <DialogDescription>{text.description}</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-4">
          <div className="space-y-2">
            <label className="text-sm font-medium" htmlFor={inputId}>
              {text.file}
            </label>
            <Input
              id={inputId}
              ref={inputRef}
              type="file"
              accept=".json,application/json"
              disabled={pending}
              onChange={(event) => {
                setFile(event.target.files?.[0] ?? null);
                setError("");
                setMessage("");
              }}
            />
          </div>
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          )}
          {message && (
            <p role="status" className="text-sm">
              {message}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={!file || pending}>
              {pending ? text.submitting : text.submit}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
