"use client";

import { AdministrationHeading } from "@/components/workspace/administration/administration-heading";
import { AuditPanel } from "@/components/workspace/administration/audit-panel";
import { DeliveryPanel } from "@/components/workspace/administration/delivery-panel";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

export default function AuditPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const nav = t.administration.navigation;
  if (user?.system_role !== "admin") return null;
  return (
    <>
      <AdministrationHeading
        title={nav.audit}
        description={nav.auditDescription}
      />
      <DeliveryPanel viewer={user.id} />
      <AuditPanel viewer={user.id} />
    </>
  );
}
