import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** 外部链接共享类(默认下行). */
export const externalLinkClass =
  "text-primary underline underline-offset-2 hover:no-underline";
/** 默认情况下不下划线的链接样式 e.g. 用于流出/加载。 */
export const externalLinkClassNoUnderline = "text-primary hover:underline";
