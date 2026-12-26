export const field =
  "bg-background border-input w-full rounded-lg border px-3 py-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring";
export const panel = "rounded-xl border bg-card p-5 space-y-4 min-w-0";
export const split = (s: string) =>
  s
    .split(/\n/)
    .map((x) => x.trim())
    .filter(Boolean);
export const month = () => {
  const d = new Date(Date.now() + 8 * 3600000);
  return (
    String(d.getUTCFullYear()) +
    "-" +
    String(d.getUTCMonth() + 1).padStart(2, "0")
  );
};
