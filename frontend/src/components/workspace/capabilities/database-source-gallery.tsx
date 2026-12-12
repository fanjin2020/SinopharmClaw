"use client";

import { useQuery } from "@tanstack/react-query";
import { DatabaseIcon } from "lucide-react";

import { useAuth } from "@/core/auth/AuthProvider";
import {
  DATABASE_SOURCE_QUERY_KEY,
  formatDatabaseSourceName,
  loadDatabaseSources,
} from "@/core/data-sources/api";
import { useI18n } from "@/core/i18n/hooks";

import { CompanyPermissionsDialog } from "./company-permissions-dialog";
import { DatabaseSourceDialog } from "./database-source-dialog";

export function DatabaseSourceGallery({ query }: { query: string }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const admin = user?.system_role === "admin";
  const sources = useQuery({
    queryKey: [...DATABASE_SOURCE_QUERY_KEY, user?.id],
    queryFn: ({ signal }) => loadDatabaseSources(signal),
    enabled: admin,
  });
  if (!admin)
    return (
      <p className="text-muted-foreground text-sm">{t.dataSources.adminOnly}</p>
    );

  const needle = query.trim().toLowerCase();
  const systemSource = sources.data?.find((source) => source.kind === "system");
  const saved = sources.data?.filter((source) => source.registered);
  const visible = saved?.filter((source) => {
    const name = formatDatabaseSourceName(source, t.dataSources.system);
    return `${name} ${source.host ?? ""} ${source.database ?? ""}`
      .toLowerCase()
      .includes(needle);
  });
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        <DatabaseSourceDialog systemSource={systemSource} />
        <CompanyPermissionsDialog />
      </div>
      {sources.error && (
        <p role="alert" className="text-destructive text-sm">
          {t.dataSources.loadFailed}
        </p>
      )}
      {saved?.length === 0 && (
        <p className="text-muted-foreground text-sm">
          {t.dataSources.noSavedConnections}
        </p>
      )}
      <ul className="grid gap-3 sm:grid-cols-2">
        {visible?.map((source) => (
          <li
            key={source.id}
            className="flex min-w-0 items-center gap-3 rounded-lg border p-4"
          >
            <DatabaseIcon className="text-muted-foreground size-5 shrink-0" />
            <div className="min-w-0">
              <p className="font-medium wrap-break-word">
                {formatDatabaseSourceName(source, t.dataSources.system)}
              </p>
              {source.kind === "postgresql" && (
                <p className="text-muted-foreground text-sm wrap-break-word">
                  PostgreSQL · {source.host}/{source.database}
                </p>
              )}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
