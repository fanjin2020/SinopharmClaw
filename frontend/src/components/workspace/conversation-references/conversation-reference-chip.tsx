import { MessagesSquareIcon, XIcon } from "lucide-react";
import Link from "next/link";

import { cn } from "@/lib/utils";

/**
 * 共享视觉为附着的对话:作曲中可移动的芯片，
 * 以及笔录中(与源相链接)的一款只读芯片。
 */
const CHIP_BASE_CLASS =
  "border-border bg-muted text-foreground inline-flex h-6 max-w-60 shrink-0 items-center gap-1 rounded-md border px-1.5 text-xs leading-none font-medium shadow-xs";

export function ConversationReferenceChip({
  title,
  href,
  className,
  onRemove,
  removeLabel,
}: {
  title: string;
  /** 当提供(而芯片是不可移动的)时，芯片会链接到源对话。 */
  href?: string;
  className?: string;
  /** 提供时，芯片会以可移动按钮的形式制作并带有相近图标。 */
  onRemove?: () => void;
  removeLabel?: string;
}) {
  const body = (
    <>
      <MessagesSquareIcon className="text-muted-foreground size-3 shrink-0" />
      <span className="min-w-0 truncate">{title}</span>
    </>
  );
  if (onRemove) {
    return (
      <button
        aria-label={removeLabel ?? `Remove ${title}`}
        className={cn(
          CHIP_BASE_CLASS,
          "hover:bg-accent cursor-pointer transition-colors",
          className,
        )}
        data-testid="conversation-reference-chip"
        onClick={onRemove}
        type="button"
      >
        {body}
        <XIcon className="text-muted-foreground size-2.5 shrink-0" />
      </button>
    );
  }
  if (href) {
    return (
      <Link
        className={cn(
          CHIP_BASE_CLASS,
          "hover:bg-accent transition-colors",
          className,
        )}
        data-testid="conversation-reference-chip"
        href={href}
        title={title}
      >
        {body}
      </Link>
    );
  }
  return (
    <span
      className={cn(CHIP_BASE_CLASS, className)}
      data-testid="conversation-reference-chip"
      title={title}
    >
      {body}
    </span>
  );
}
