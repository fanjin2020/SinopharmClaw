"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { useAuth } from "@/core/auth/AuthProvider";
import {
  DATABASE_SOURCE_QUERY_KEY,
  formatDatabaseSourceName,
  loadDatabaseSources,
} from "@/core/data-sources/api";
import { useI18n } from "@/core/i18n/hooks";

export function AgentDatabaseSources({
  value,
  onChange,
}: {
  value: string[];
  onChange: (value: string[]) => void;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const admin = user?.system_role === "admin";
  const sources = useQuery({
    queryKey: [...DATABASE_SOURCE_QUERY_KEY, user?.id],
    queryFn: ({ signal }) => loadDatabaseSources(signal),
    enabled: admin,
  });
  if (!admin) return null;
  const bindable = sources.data?.filter(
    (source) => source.registered || value.includes(source.id),
  );

  return (
    <fieldset className="space-y-2 rounded-md border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">{t.dataSources.title}</p>
        <Link
          className="text-primary text-sm underline"
          href="/workspace/capabilities?tab=database-sources"
        >
          {t.capabilities.title}
        </Link>
      </div>
      <p className="text-muted-foreground text-xs">
        {t.dataSources.settingsHint}
      </p>
      {sources.error && (
        <p role="alert" className="text-destructive text-sm">
          {t.dataSources.loadFailed}
        </p>
      )}
      {bindable?.length === 0 && (
        <p className="text-muted-foreground text-sm">
          {t.dataSources.noSavedConnections}
        </p>
      )}
      {bindable?.map((source) => (
        <label key={source.id} className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={value.includes(source.id)}
            onChange={(event) => {
              onChange(
                event.target.checked
                  ? [...value, source.id]
                  : value.filter((id) => id !== source.id),
              );
            }}
          />
          {formatDatabaseSourceName(source, t.dataSources.system)}
        </label>
      ))}
    </fieldset>
  );
}
