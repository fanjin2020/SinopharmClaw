/**
 * 人类时间格式化用于预定任务:"明天9:00","Fri 09:00",
 * "Oct 9:09:00". 纯函数。相对日词来自
 * `t.scheduledTasks.time`,因此本模块从未将一个地块本身捆绑。
 */

import type { ScheduledTask } from "./types";

/** `t.scheduledTasks.time`:"{time}' 相对天数的模板和观众自己的时间。 */
export type TaskTimeLabels = {
  today: string;
  tomorrow: string;
  yesterday: string;
  yourTime: string;
};

export type FormatTaskTimeOptions = {
  /** IANA 区间时间以上所示。 */
  timeZone: string;
  /** App locale ("en- US ","zh- CN ");任何以"zh"格式为汉语开头的。 */
  locale: string;
  labels: TaskTimeLabels;
  now?: Date;
};

const DAY_MS = 24 * 60 * 60 * 1000;

type ZonedParts = {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  weekday: number;
};

const WEEKDAY_INDEX: Record<string, number> = {
  Sun: 0,
  Mon: 1,
  Tue: 2,
  Wed: 3,
  Thu: 4,
  Fri: 5,
  Sat: 6,
};

function zonedParts(date: Date, timeZone: string): ZonedParts {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hourCycle: "h23",
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    weekday: "short",
  }).formatToParts(date);
  const get = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((part) => part.type === type)?.value ?? "";
  return {
    year: Number(get("year")),
    month: Number(get("month")),
    day: Number(get("day")),
    hour: Number(get("hour")) % 24,
    minute: Number(get("minute")),
    weekday: WEEKDAY_INDEX[get("weekday")] ?? 0,
  };
}

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

const EN_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const ZH_WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
const EN_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

function isZh(locale: string): boolean {
  return locale.toLowerCase().startsWith("zh");
}

/**
 * 日历日标签为 `date`,相对 `now`,两者均在 `timeZone` 中被读取;
 * null 对于平日，没有 `labels`
 * 没有相亲的字，所以今天/明天/月经日读作平日。
 */
function dayPart(
  date: ZonedParts,
  now: ZonedParts,
  {
    locale,
    labels,
  }: { locale: string; labels?: FormatTaskTimeOptions["labels"] },
): { relative: string | null; absolute: string } {
  const diff = Math.round(
    (Date.UTC(date.year, date.month - 1, date.day) -
      Date.UTC(now.year, now.month - 1, now.day)) /
      DAY_MS,
  );
  const zh = isZh(locale);
  if (labels) {
    if (diff === 0) return { relative: labels.today, absolute: "" };
    if (diff === 1) return { relative: labels.tomorrow, absolute: "" };
    if (diff === -1) return { relative: labels.yesterday, absolute: "" };
  }
  if (labels && diff > 1 && diff < 7) {
    const weekday = (zh ? ZH_WEEKDAYS : EN_WEEKDAYS)[date.weekday] ?? "";
    return { relative: null, absolute: weekday };
  }
  const sameYear = date.year === now.year;
  if (zh) {
    return {
      relative: null,
      absolute: `${sameYear ? "" : `${date.year}年`}${date.month}月${date.day}日`,
    };
  }
  const month = EN_MONTHS[date.month - 1] ?? "";
  return {
    relative: null,
    absolute: sameYear
      ? `${month} ${date.day}`
      : `${month} ${date.day}, ${date.year}`,
  };
}

function render(
  iso: string,
  options: Omit<FormatTaskTimeOptions, "labels"> & {
    labels?: FormatTaskTimeOptions["labels"];
  },
): { day: string; time: string; text: string } | null {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return null;
  }
  let parts: ZonedParts;
  let nowParts: ZonedParts;
  try {
    parts = zonedParts(date, options.timeZone);
    nowParts = zonedParts(options.now ?? new Date(), options.timeZone);
  } catch {
    // 未知区域名。
    return null;
  }
  const time = `${pad2(parts.hour)}:${pad2(parts.minute)}`;
  const { relative, absolute } = dayPart(parts, nowParts, options);
  if (relative !== null) {
    return {
      day: relative,
      time,
      text: relative.replace("{time}", time),
    };
  }
  return { day: absolute, time, text: `${absolute} ${time}` };
}

/**
 * "今天9:00","明天9:00","昨天9:00","Fri 09:00"(在前
 * 一周内),其他"Oct 99:00"/"10. 1179a 09:00"(当年不
 * 同时才使用). 24小时时间，读取 `timeZone`. 返回",以无效值表示。
 */
export function formatTaskTime(
  iso: string,
  options: FormatTaskTimeOptions,
): string {
  return render(iso, options)?.text ?? "";
}

/**
 * 绝对的"Oct 7 09:00"/"10/117/00:00
 * "(当年它与 `now` 不同时),用
 * 于手头没有相对日标签的地方，返回""以无效值表示。
 */
export function formatTaskDateTime(
  iso: string,
  options: Omit<FormatTaskTimeOptions, "labels">,
): string {
  return render(iso, options)?.text ?? "";
}

/**
 * 当浏览器的浏览区不同时，任务区的时间，加上"-{
 * time}您的时间"(当它也不同时，才会重复).
 */
export function formatWithViewerTime(
  iso: string,
  taskTimeZone: string,
  options: Omit<FormatTaskTimeOptions, "timeZone"> & {
    viewerTimeZone?: string;
  },
): string {
  const task = render(iso, { ...options, timeZone: taskTimeZone });
  if (!task) {
    return "";
  }
  const viewerTimeZone = options.viewerTimeZone ?? browserTimeZone();
  if (sameZone(viewerTimeZone, taskTimeZone, iso)) {
    return task.text;
  }
  const viewer = render(iso, { ...options, timeZone: viewerTimeZone });
  if (!viewer) {
    return task.text;
  }
  const viewerText = viewer.day === task.day ? viewer.time : viewer.text;
  return `${task.text} · ${options.labels.yourTime.replace("{time}", viewerText)}`;
}

/** 同一区名，或两个名称显示同一时间的墙上时间，以示这一瞬间。 */
function sameZone(a: string, b: string, iso: string): boolean {
  if (a === b) {
    return true;
  }
  try {
    const date = new Date(iso);
    const left = zonedParts(date, a);
    const right = zonedParts(date, b);
    return (
      left.year === right.year &&
      left.month === right.month &&
      left.day === right.day &&
      left.hour === right.hour &&
      left.minute === right.minute
    );
  } catch {
    return false;
  }
}

/** 取景器的 IANA 区，或浏览器无法分辨时的" UTC ". */
export function browserTimeZone(): string {
  try {
    const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (typeof timeZone === "string" && timeZone.length > 0) {
      return timeZone;
    }
  } catch {
    // resolvedOptions unavailable
  }
  return "UTC";
}

/**
 * 任务的时间以显示。 中间任务运行在已过去的时间， 因此
 * 它们使用查看器的区域， 并且从未存储一个没有区域的任
 * 务的占地符 `UTC`; 其他任务都使用它自己的区域。
 */
export function displayTimeZone(
  task: Pick<ScheduledTask, "schedule_type" | "timezone">,
): string {
  if (task.schedule_type === "interval") {
    return browserTimeZone();
  }
  return task.timezone || browserTimeZone();
}

/**
 * 短到可以引用中刑的长篇摘要: 第一句， 不得附加句子
 * 的出句( 模板增加了自己的出句), 最多 `max`
 * 字符， 并带有椭圆形。 全文保留在链接的出句中。
 *
 * 预算计数码分，所以切分时的emoji从不被分出为独一代位
 * `conversation-outline.ts` 和
 * `tool-detail-preview.ts`,各自限制时遵循相同的规则。
 */
export function briefReason(summary: string, max = 120): string {
  const text = summary.replace(/\s+/g, " ").trim();
  const sentenceEnd = /[。！？]|[.!?](?=\s|$)/.exec(text);
  const first = sentenceEnd ? text.slice(0, sentenceEnd.index + 1) : text;
  const bare = first.replace(/[\s。．.！!？?；;，,、:：]+$/u, "");
  const characters = Array.from(bare);
  if (characters.length <= max) {
    return bare;
  }
  return `${characters
    .slice(0, Math.max(0, max - 1))
    .join("")
    .trimEnd()}…`;
}
