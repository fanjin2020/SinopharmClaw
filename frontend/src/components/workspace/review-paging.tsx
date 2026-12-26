import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export type PageFilter = { page: number; state: string; search: string };
export const firstPage: PageFilter = { page: 1, state: "", search: "" };

export function Pager({
  page,
  count,
  size,
  change,
  label,
}: {
  page: number;
  count: number;
  size: number;
  change: (page: number) => void;
  label: string;
}) {
  const pages = Math.max(1, Math.ceil(count / size));
  if (pages === 1 && page === 1) return null;
  return (
    <nav
      aria-label={label}
      className="flex flex-wrap items-center gap-2 py-2 text-xs"
    >
      <span>
        {label} · {count} 项 · 第 {page} / {pages} 页
      </span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={page === 1}
        onClick={() => change(page - 1)}
      >
        上一页
      </Button>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={page >= pages}
        onClick={() => change(page + 1)}
      >
        下一页
      </Button>
    </nav>
  );
}

export function ReviewFilter({
  value,
  change,
  states,
  placeholder,
}: {
  value: PageFilter;
  change: (next: PageFilter) => void;
  states: Record<string, string>;
  placeholder: string;
}) {
  return (
    <form
      className="flex flex-wrap items-center gap-2 py-2"
      onSubmit={(e) => {
        e.preventDefault();
        const form = new FormData(e.currentTarget);
        const state = form.get("state");
        const search = form.get("search");
        change({
          page: 1,
          state: typeof state === "string" ? state : "",
          search: typeof search === "string" ? search.trim() : "",
        });
      }}
    >
      <select
        className="rounded border px-2 py-1.5"
        name="state"
        aria-label="筛选状态"
        defaultValue={value.state}
      >
        <option value="">全部状态</option>
        {Object.entries(states).map(([key, label]) => (
          <option key={key} value={key}>
            {label}
          </option>
        ))}
      </select>
      <Input
        type="search"
        className="max-w-xs"
        name="search"
        maxLength={80}
        aria-label={placeholder}
        placeholder={placeholder}
        defaultValue={value.search}
      />
      <Button type="submit" size="sm" variant="outline">
        按条件查询
      </Button>
    </form>
  );
}
