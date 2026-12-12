"use client";

import { useQueryClient } from "@tanstack/react-query";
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
  deleteOrganizationRecord,
  ORGANIZATION_QUERY_KEY,
  type OrganizationKind,
} from "@/core/organization/api";

export function OrganizationDeleteDialog({
  kind,
  id,
  name,
  viewerId,
  onClose,
  onDeleted,
}: {
  kind: OrganizationKind;
  id: string;
  name: string;
  viewerId: string;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const { t } = useI18n();
  const text = t.administration.records;
  const client = useQueryClient();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function remove() {
    setPending(true);
    setError("");
    try {
      await deleteOrganizationRecord(kind, id);
      void client.invalidateQueries({
        queryKey: [ORGANIZATION_QUERY_KEY, viewerId],
      });
      onDeleted();
    } catch (failure) {
      setError(
        failure instanceof GatewayApiError ? failure.message : text.failed,
      );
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
          <DialogTitle>
            {text.title
              .replace("{action}", text.delete)
              .replace("{kind}", text[kind])}
          </DialogTitle>
          <DialogDescription>
            {text.deleteDescription.replace("{name}", name)}
          </DialogDescription>
        </DialogHeader>
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={pending} onClick={onClose}>
            {t.common.cancel}
          </Button>
          <Button
            variant="destructive"
            disabled={pending}
            onClick={() => void remove()}
          >
            {pending ? t.common.loading : text.delete}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
