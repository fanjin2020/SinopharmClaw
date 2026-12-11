import type { ScheduledTask } from "./types";

/** 字面，大小写不敏感标题/即时匹配。空白查询匹配所有任务。 */
export function matchesScheduledTaskQuery(
  task: Pick<ScheduledTask, "title" | "prompt">,
  query: string,
): boolean {
  const needle = query.trim().toLowerCase();
  return (
    !needle ||
    task.title.toLowerCase().includes(needle) ||
    task.prompt.toLowerCase().includes(needle)
  );
}
