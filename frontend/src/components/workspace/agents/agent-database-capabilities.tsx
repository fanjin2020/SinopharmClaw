import { type DatabaseCapabilities, reportFormats } from "@/core/agents/types";
import { useI18n } from "@/core/i18n/hooks";

const flags = [
  "auto_route",
  "general_chat",
  "data_query",
  "skill_guidance",
  "report_history",
] as const;

export function AgentDatabaseCapabilities({
  value,
  onChange,
}: {
  value: DatabaseCapabilities;
  onChange: (next: DatabaseCapabilities) => void;
}) {
  const { t } = useI18n();
  const copy = t.agents.databaseCapabilities;
  return (
    <fieldset className="space-y-3 rounded-md border p-3">
      <legend className="px-1 text-sm font-medium">{copy.title}</legend>
      <div className="grid grid-cols-2 gap-x-3 gap-y-2">
        {flags.map((key) => (
          <label key={key} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={value[key]}
              onChange={(e) => onChange({ ...value, [key]: e.target.checked })}
            />
            {copy[key]}
          </label>
        ))}
      </div>
      <p className="text-muted-foreground text-xs">
        {value.auto_route ? copy.hint : copy.manualHint}
      </p>
      <div className="flex flex-wrap items-center gap-3 border-t pt-3 text-sm">
        <span className="font-medium">{copy.formats}</span>
        {reportFormats.map((format) => (
          <label className="flex items-center gap-1.5" key={format}>
            <input
              type="checkbox"
              checked={value.export_formats.includes(format)}
              onChange={(e) => {
                const enabled = e.target.checked;
                onChange({
                  ...value,
                  export_formats: reportFormats.filter((item) =>
                    item === format
                      ? enabled
                      : value.export_formats.includes(item),
                  ),
                });
              }}
            />
            {copy[format]}
          </label>
        ))}
      </div>
      <p className="text-muted-foreground text-xs">{copy.historyHint}</p>
    </fieldset>
  );
}
