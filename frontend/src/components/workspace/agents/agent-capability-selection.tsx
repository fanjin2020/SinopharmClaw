"use client";

import { useAgentToolGroups } from "@/core/agents";
import { capabilityCopy } from "@/core/capabilities/copy";
import { useCapabilityInstallations } from "@/core/capabilities/hooks";
import { useI18n } from "@/core/i18n/hooks";

function Selection({
  adapter,
  value,
  onChange,
  explicitSelectionHint,
}: {
  adapter: "mcp" | "skills";
  value: string[] | null;
  onChange: (value: string[] | null) => void;
  explicitSelectionHint?: string;
}) {
  const { locale, t } = useI18n();
  const copy = capabilityCopy(locale);
  const query = useCapabilityInstallations(adapter);
  const items = (query.data?.items ?? []).filter(
    (item) => item.installed && item.selectable !== false,
  );
  const options = new Map(
    items.map((item) => [
      adapter === "skills" ? item.reference : item.id,
      adapter === "skills" && item.enabled === false
        ? item.name + " (" + copy.disabledSkill + ")"
        : item.name,
    ]),
  );
  const selected = value ?? [];
  for (const id of selected)
    if (!options.has(id)) options.set(id, `${id} (${copy.unavailable})`);
  return (
    <fieldset className="space-y-2 rounded-lg border p-3">
      <legend className="px-1 text-sm font-medium">
        {adapter === "mcp" ? copy.plugins : copy.skills}
      </legend>
      {explicitSelectionHint ? (
        <p className="text-muted-foreground text-xs leading-5">
          {explicitSelectionHint}
        </p>
      ) : (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={value === null}
            onChange={(event) => onChange(event.target.checked ? null : [])}
          />
          {copy.all}
        </label>
      )}
      {query.isLoading && (
        <p className="text-muted-foreground text-xs">{t.common.loading}</p>
      )}
      {query.isError && (
        <p role="alert" className="text-destructive text-xs">
          {copy.adapterError}
        </p>
      )}
      {(value !== null || explicitSelectionHint) && (
        <div className="max-h-44 space-y-2 overflow-y-auto">
          {[...options].map(([id, name]) => (
            <label key={id} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={selected.includes(id)}
                onChange={(event) =>
                  onChange(
                    event.target.checked
                      ? [...selected, id]
                      : selected.filter((item) => item !== id),
                  )
                }
              />
              {name}
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

function ToolGroupSelection({
  value,
  onChange,
}: {
  value: string[] | null;
  onChange: (value: string[] | null) => void;
}) {
  const { t } = useI18n();
  const { toolGroups, isLoading, error } = useAgentToolGroups();
  const options = new Map(toolGroups.map((name) => [name, name]));
  for (const name of value ?? []) {
    if (!options.has(name)) {
      options.set(
        name,
        !isLoading && !error
          ? `${name} (${t.agents.settingsToolGroupUnavailable})`
          : name,
      );
    }
  }

  return (
    <fieldset className="space-y-2 rounded-lg border p-3">
      <legend className="px-1 text-sm font-medium">
        {t.agents.settingsToolGroups}
      </legend>
      <p className="text-muted-foreground text-xs leading-5">
        {t.agents.settingsToolGroupsHint}
      </p>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={value === null}
          onChange={(event) => onChange(event.target.checked ? null : [])}
        />
        {t.agents.settingsToolGroupsAll}
      </label>
      {isLoading && (
        <p className="text-muted-foreground text-xs">{t.common.loading}</p>
      )}
      {error && (
        <p role="alert" className="text-destructive text-xs">
          {t.agents.settingsToolGroupsLoadFailed}
        </p>
      )}
      {value !== null && (
        <div className="max-h-44 space-y-2 overflow-y-auto">
          {[...options].map(([name, label]) => (
            <label key={name} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={value.includes(name)}
                onChange={(event) =>
                  onChange(
                    event.target.checked
                      ? [...value, name]
                      : value.filter((item) => item !== name),
                  )
                }
              />
              {label}
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}
export function AgentCapabilitySelection({
  plugins,
  skills,
  toolGroups,
  onPluginsChange,
  onSkillsChange,
  onToolGroupsChange,
  databaseBound = false,
}: {
  plugins: string[] | null;
  skills: string[] | null;
  toolGroups: string[] | null;
  onPluginsChange: (value: string[] | null) => void;
  onSkillsChange: (value: string[] | null) => void;
  onToolGroupsChange: (value: string[] | null) => void;
  databaseBound?: boolean;
}) {
  const { locale } = useI18n();
  const copy = capabilityCopy(locale);
  if (databaseBound) {
    return (
      <Selection
        adapter="skills"
        value={skills}
        onChange={onSkillsChange}
        explicitSelectionHint={copy.databaseSkillsHint}
      />
    );
  }

  return (
    <details className="space-y-3 rounded-lg border p-3">
      <summary className="cursor-pointer text-sm font-medium">
        {copy.selectionTitle}
      </summary>
      <p className="text-muted-foreground text-xs leading-5">{copy.hint}</p>
      <Selection adapter="mcp" value={plugins} onChange={onPluginsChange} />
      <Selection adapter="skills" value={skills} onChange={onSkillsChange} />
      <ToolGroupSelection value={toolGroups} onChange={onToolGroupsChange} />
    </details>
  );
}
