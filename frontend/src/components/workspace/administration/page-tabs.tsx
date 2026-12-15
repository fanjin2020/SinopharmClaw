import { cn } from "@/lib/utils";

export const pageTab = (active: boolean) =>
  cn(
    "inline-flex min-h-11 shrink-0 items-center gap-1.5 border-b-2 px-2.5 text-sm transition-colors md:min-h-10",
    active
      ? "border-primary text-primary font-medium"
      : "text-muted-foreground hover:text-foreground border-transparent",
  );

export function PageTabs<T extends string>({
  label,
  tabs,
  active,
  select,
  disabled,
}: {
  label: string;
  tabs: readonly (readonly [T, string])[];
  active: T;
  select: (value: T) => void;
  disabled?: (value: T) => boolean;
}) {
  return (
    <nav aria-label={label} className="flex flex-wrap gap-x-2 border-b">
      {tabs.map(([key, name]) => (
        <button
          key={key}
          type="button"
          className={cn(pageTab(active === key), "disabled:opacity-50")}
          disabled={disabled?.(key)}
          aria-pressed={active === key}
          onClick={() => select(key)}
        >
          {name}
        </button>
      ))}
    </nav>
  );
}
