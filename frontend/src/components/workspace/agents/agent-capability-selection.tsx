"use client";

import { useState } from "react";

import { Input } from "@/components/ui/input";
import { skillTitle } from "@/components/workspace/capabilities/skill-presentation";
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
  const [search, setSearch] = useState("");
  const isSkill = adapter === "skills";
  const selected = value ?? [];
  const items = (query.data?.items ?? []).filter(
    (item) => item.installed && item.selectable !== false,
  );
  const options = new Map(
    items.map((item) => [isSkill ? item.reference : item.id, item] as const),
  );
  // 只过滤显示项，保留搜索之外以及暂时不可用的历史绑定，避免保存时静默丢失。
  const ids = Array.from(new Set([...options.keys(), ...selected]));
  const searchLabel = locale === "en-US" ? "Search skills" : "搜索技能";
  if (isSkill)
    ids.sort(
      (a, b) =>
        Number(options.get(b)?.category === "custom") -
        Number(options.get(a)?.category === "custom"),
    );
  const rows = ids.flatMap((id) => {
    const item = options.get(id);
    const title = isSkill ? skillTitle(id, locale, item?.category) : id;
    const name = title === id ? (item?.name ?? id) : title;
    if (
      isSkill &&
      ![id, name, item?.description]
        .join(" ")
        .toLowerCase()
        .includes(search.trim().toLowerCase())
    )
      return [];
    const disabled = isSkill && item?.enabled === false;
    const label = disabled
      ? name + " (" + copy.disabledSkill + ")"
      : !item && !query.isLoading && !query.isError
        ? name + " (" + copy.unavailable + ")"
        : name;
    const source =
      isSkill && item?.category === "custom"
        ? t.capabilities.custom
        : isSkill && item?.category === "public"
          ? t.capabilities.builtin
          : null;
    return [{ id, label, disabled, source }];
  });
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
        <>
          {isSkill && (
            <div className="flex items-center gap-2">
              <Input
                type="search"
                value={search}
                placeholder={t.capabilities.searchSkills}
                aria-label={searchLabel}
                onChange={(event) => setSearch(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") event.preventDefault();
                }}
                className="h-8 min-w-0 text-sm"
              />
              <span className="text-muted-foreground shrink-0 text-xs">
                {locale === "en-US" ? "Selected" : "已选"} {selected.length}
              </span>
            </div>
          )}
          <div className="max-h-60 space-y-2 overflow-y-auto overscroll-contain">
            {isSkill && !rows.length && !query.isLoading && !query.isError && (
              <p className="text-muted-foreground text-xs">
                {t.capabilities.noResults}
              </p>
            )}
            {rows.map(({ id, label, disabled, source }) => (
              <label
                key={id}
                title={id}
                className="flex items-center gap-2 text-sm"
              >
                <input
                  type="checkbox"
                  aria-label={label}
                  disabled={disabled && !selected.includes(id)}
                  checked={selected.includes(id)}
                  onChange={(event) =>
                    onChange(
                      event.target.checked
                        ? [...selected, id]
                        : selected.filter((item) => item !== id),
                    )
                  }
                />
                <span className="min-w-0 break-all">{label}</span>
                {source && (
                  <span className="text-muted-foreground ml-auto shrink-0 text-xs">
                    {source}
                  </span>
                )}
              </label>
            ))}
          </div>
        </>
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
