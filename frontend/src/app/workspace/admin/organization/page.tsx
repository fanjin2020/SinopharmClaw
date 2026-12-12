"use client";

import { AdministrationHeading } from "@/components/workspace/administration/administration-heading";
import { OrganizationImportDialog } from "@/components/workspace/administration/organization-import-dialog";
import { OrganizationTree } from "@/components/workspace/administration/organization-tree";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

export default function OrganizationPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  if (!user) return null;
  return (
    <>
      <AdministrationHeading
        title={t.administration.organization.title}
        actions={<OrganizationImportDialog viewerId={user.id} />}
      />
      <div className="rounded-lg border p-3">
        <OrganizationTree viewerId={user.id} />
      </div>
    </>
  );
}
