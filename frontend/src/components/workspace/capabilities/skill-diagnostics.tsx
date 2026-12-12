"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangleIcon, RefreshCwIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/core/i18n/hooks";
import { loadSkillDiagnostics, reloadSkills } from "@/core/skills/api";
import { refreshSkillViews } from "@/core/skills/refresh";

export function SkillDiagnostics({
  userId,
  renderToolbar,
}: {
  userId: string;
  renderToolbar?: (reload: ReactNode) => ReactNode;
}) {
  const { t } = useI18n();
  const text = t.settings.skills;
  const client = useQueryClient();
  const queryKey = ["skill-diagnostics", userId];
  const diagnostics = useQuery({
    queryKey,
    queryFn: ({ signal }) => loadSkillDiagnostics(signal),
    retry: false,
  });
  const reload = useMutation({
    mutationFn: reloadSkills,
    onSuccess: async () => {
      await Promise.all([
        refreshSkillViews(client),
        client.invalidateQueries({ queryKey }),
      ]);
    },
  });
  const failures = diagnostics.data ?? [];
  const reloadButton = (
    <Button
      size="sm"
      variant="outline"
      disabled={reload.isPending || diagnostics.isFetching}
      onClick={() => reload.mutate()}
    >
      <RefreshCwIcon
        className={reload.isPending ? "size-4 animate-spin" : "size-4"}
      />
      {reload.isPending ? text.diagnosticsRefreshing : text.diagnosticsRefresh}
    </Button>
  );
  return (
    <div className="space-y-3">
      {renderToolbar ? (
        renderToolbar(reloadButton)
      ) : (
        <div className="flex justify-end">{reloadButton}</div>
      )}
      <p className="text-muted-foreground text-xs">{text.diagnosticsScope}</p>
      {(diagnostics.isError || reload.isError) && (
        <p role="alert" className="text-destructive text-sm">
          {reload.isError
            ? text.diagnosticsReloadFailed
            : text.diagnosticsFailed}
        </p>
      )}
      {failures.length > 0 && (
        <section
          aria-label={text.diagnosticsTitle}
          className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-4"
        >
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <AlertTriangleIcon className="size-4 text-amber-600" />
            {text.diagnosticsTitle}
          </h3>
          <ul className="mt-3 space-y-3">
            {failures.map((failure) => (
              <li
                key={`${failure.package}/${failure.path}`}
                className="text-sm"
              >
                <code className="break-all">{`${failure.package}/${failure.path}${failure.line == null ? "" : `:${failure.line}${failure.column == null ? "" : `:${failure.column}`}`}`}</code>
                <p className="mt-1">{text.diagnosticsInvalid}</p>
                {failure.hint === "quote_colon_value" && (
                  <p className="text-muted-foreground">
                    {text.diagnosticsQuote}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
