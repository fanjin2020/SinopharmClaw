import { XIcon } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * 共享视觉用于 a `@skill` 活化，
 * 既用作作曲家可移动芯片，也用作聊天记录中只
 * 读芯片。 保持单一的真谛源意味着两个在锁步中
 * 停留，而不是在他们的"尾风"课中分道扬镳。
 */
const CHIP_BASE_CLASS =
  "border-primary/20 bg-primary/10 text-primary inline-flex h-6 shrink-0 items-center rounded-md border px-1.5 font-mono text-xs leading-none font-medium shadow-xs";

export function SlashSkillChip({
  name,
  className,
  onRemove,
  removeLabel,
  disabled = false,
}: {
  name: string;
  className?: string;
  /** 提供时，芯片会以可移动按钮的形式制作并带有相近图标。 */
  onRemove?: () => void;
  removeLabel?: string;
  disabled?: boolean;
}) {
  if (onRemove) {
    return (
      <button
        aria-label={removeLabel ?? `Remove @${name}`}
        className={cn(
          CHIP_BASE_CLASS,
          "hover:bg-primary/20 cursor-pointer gap-1 transition-colors",
          className,
        )}
        disabled={disabled}
        onClick={onRemove}
        type="button"
      >
        <span className="min-w-0 truncate">@{name}</span>
        <XIcon className="text-primary/70 size-2.5 shrink-0" />
      </button>
    );
  }

  return (
    <span className={cn(CHIP_BASE_CLASS, "max-w-full", className)}>
      @{name}
    </span>
  );
}
