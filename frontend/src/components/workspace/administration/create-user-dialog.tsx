"use client";

import { useId, useState } from "react";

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
import { createUserAccount } from "@/core/auth/admin-users";
import { useI18n } from "@/core/i18n/hooks";

export function CreateUserDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: () => void;
}) {
  const { t } = useI18n();
  const text = t.administration.users;
  const emailId = useId();
  const passwordId = useId();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = new FormData(event.currentTarget);
    const email = form.get("email");
    const password = form.get("password");
    if (typeof email !== "string" || typeof password !== "string") {
      setError(text.invalidAccount);
      return;
    }
    setError("");
    setPending(true);
    try {
      await createUserAccount({ email: email.trim(), password });
      onCreated();
    } catch (failure) {
      if (
        failure instanceof GatewayApiError &&
        failure.code === "email_already_exists"
      ) {
        setError(text.emailExists);
      } else if (failure instanceof GatewayApiError && failure.status === 422) {
        setError(text.invalidAccount);
      } else {
        setError(text.createFailed);
      }
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent showCloseButton={!pending}>
        <DialogHeader>
          <DialogTitle>{text.add}</DialogTitle>
          <DialogDescription>{text.createDescription}</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={submit}>
          <fieldset className="space-y-4" disabled={pending}>
            <div className="space-y-1.5">
              <label htmlFor={emailId} className="text-sm font-medium">
                {t.account.email}
              </label>
              <Input
                id={emailId}
                name="email"
                type="email"
                autoComplete="off"
                required
              />
            </div>
            <div className="space-y-1.5">
              <label htmlFor={passwordId} className="text-sm font-medium">
                {text.initialPassword}
              </label>
              <Input
                id={passwordId}
                name="password"
                type="password"
                autoComplete="new-password"
                aria-describedby={`${passwordId}-hint`}
                required
                minLength={8}
              />
              <p
                id={`${passwordId}-hint`}
                className="text-muted-foreground text-sm"
              >
                {text.passwordHint}
              </p>
            </div>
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
              onClick={onClose}
              disabled={pending}
            >
              {t.common.cancel}
            </Button>
            <Button type="submit" disabled={pending}>
              {pending ? t.common.loading : text.add}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
