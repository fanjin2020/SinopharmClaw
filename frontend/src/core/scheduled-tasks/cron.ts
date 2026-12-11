/**
 * 预定任务表的 Cron 预设帮助器。
 *
 * 纯函数，没有外接道具。 由预设产生的克龙表达式是由我们产生的，因此我们不
 * 需要分析任意克龙来寻找幸福的路径。 使用克龙来表达我们所创造的克龙表达式。
 * `parseCron` 只能绕来绕去我们的
 * 克南克形状并回到 `custom` 其它东西
 */

import {
  displayTimeZone,
  formatTaskDateTime,
  formatTaskTime,
  type TaskTimeLabels,
} from "./format";
import type { ScheduledTask } from "./types";

export type CronPreset = "hourly" | "daily" | "weekly" | "monthly" | "custom";

export type Weekday = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";

export type CronParts = {
  minute?: number;
  hour?: number;
  weekdays?: Weekday[];
  dayOfMonth?: number;
  raw?: string;
};

export type ScheduleType = "once" | "cron" | "interval";

export type IntervalUnit = "seconds" | "minutes" | "hours";

export const MAX_INTERVAL_SECONDS = 30 * 24 * 60 * 60;
export const DEFAULT_INTERVAL_MIN_SECONDS = 60;

export type ScheduleFormState = {
  scheduleType: ScheduleType;
  preset?: CronPreset;
  parts?: CronParts;
  /** 日期时间 -- -- 当地墙值 " YYYY - MM - DDTHH:mm",解释为 `timezone`. */
  runAtLocal?: string;
  intervalAmount?: number;
  intervalUnit?: IntervalUnit;
  timezone: string;
};

export function intervalToSeconds(amount: number, unit: IntervalUnit): number {
  if (!Number.isInteger(amount) || amount < 1) {
    throw new Error("interval amount must be a positive integer");
  }
  if (unit === "hours") {
    return amount * 3600;
  }
  if (unit === "minutes") {
    return amount * 60;
  }
  return amount;
}

export function secondsToInterval(everySeconds: number): {
  amount: number;
  unit: IntervalUnit;
} {
  if (
    Number.isInteger(everySeconds) &&
    everySeconds >= 3600 &&
    everySeconds % 3600 === 0
  ) {
    return { amount: everySeconds / 3600, unit: "hours" };
  }
  if (
    Number.isInteger(everySeconds) &&
    everySeconds >= 60 &&
    everySeconds % 60 === 0
  ) {
    return { amount: everySeconds / 60, unit: "minutes" };
  }
  return {
    amount: Math.max(1, Math.trunc(everySeconds) || 1),
    unit: "seconds",
  };
}

export function maxIntervalAmount(unit: IntervalUnit): number {
  if (unit === "hours") {
    return MAX_INTERVAL_SECONDS / 3600;
  }
  if (unit === "minutes") {
    return MAX_INTERVAL_SECONDS / 60;
  }
  return MAX_INTERVAL_SECONDS;
}

/**
 * 服务器接受的最小数额 `unit`. `minSeconds` 是服务器的
 * `scheduler.min_once_delay_seconds`
 * `/api/features`,因此一个楼层较大的服务器从来不让表格提交它会拒绝的间隔。
 */
export function minIntervalAmount(
  unit: IntervalUnit,
  minSeconds: number = DEFAULT_INTERVAL_MIN_SECONDS,
): number {
  const floor =
    Number.isFinite(minSeconds) && minSeconds > 0
      ? minSeconds
      : DEFAULT_INTERVAL_MIN_SECONDS;
  const unitSeconds = unit === "hours" ? 3600 : unit === "minutes" ? 60 : 1;
  return Math.max(1, Math.ceil(floor / unitSeconds));
}

export function clampIntervalAmount(
  amount: number,
  unit: IntervalUnit,
  minSeconds?: number,
): number {
  const min = minIntervalAmount(unit, minSeconds);
  if (!Number.isFinite(amount)) {
    return min;
  }
  return Math.min(Math.max(min, Math.trunc(amount)), maxIntervalAmount(unit));
}

export function hasScheduleSpec(spec: {
  cron?: unknown;
  run_at?: unknown;
  every_seconds?: unknown;
}): boolean {
  if (typeof spec.cron === "string" && spec.cron.trim()) {
    return true;
  }
  if (typeof spec.run_at === "string" && spec.run_at.trim()) {
    return true;
  }
  return typeof spec.every_seconds === "number" && spec.every_seconds > 0;
}

export type ScheduleLocale = "en" | "zh";

export const WEEKDAYS: Weekday[] = [
  "mon",
  "tue",
  "wed",
  "thu",
  "fri",
  "sat",
  "sun",
];

const WEEKDAY_TO_CRON: Record<Weekday, string> = {
  mon: "1",
  tue: "2",
  wed: "3",
  thu: "4",
  fri: "5",
  sat: "6",
  sun: "0",
};

const CRON_TO_WEEKDAY: Record<string, Weekday> = {
  "0": "sun",
  "1": "mon",
  "2": "tue",
  "3": "wed",
  "4": "thu",
  "5": "fri",
  "6": "sat",
  "7": "sun",
};

const EN_WEEKDAY: Record<Weekday, string> = {
  mon: "Mon",
  tue: "Tue",
  wed: "Wed",
  thu: "Thu",
  fri: "Fri",
  sat: "Sat",
  sun: "Sun",
};

const ZH_WEEKDAY: Record<Weekday, string> = {
  mon: "周一",
  tue: "周二",
  wed: "周三",
  thu: "周四",
  fri: "周五",
  sat: "周六",
  sun: "周日",
};

function clamp(
  value: number | undefined,
  min: number,
  max: number,
  fallback: number,
): number {
  const n =
    typeof value === "number" && Number.isFinite(value) ? value : fallback;
  return Math.max(min, Math.min(max, Math.trunc(n)));
}

export function pad2(n: number): string {
  return String(Math.trunc(Number.isFinite(n) ? n : 0)).padStart(2, "0");
}

function orderedWeekdays(days: Weekday[] | undefined): Weekday[] {
  const set = new Set(days ?? []);
  return WEEKDAYS.filter((w) => set.has(w));
}

export function serializeCron(preset: CronPreset, parts: CronParts): string {
  const m = clamp(parts.minute, 0, 59, 0);
  const h = clamp(parts.hour, 0, 23, 9);
  switch (preset) {
    case "hourly":
      return `${m} * * * *`;
    case "daily":
      return `${m} ${h} * * *`;
    case "weekly": {
      const ordered = orderedWeekdays(parts.weekdays);
      if (ordered.length === 0) {
        return `${m} ${h} * * *`;
      }
      const dow = ordered.map((w) => WEEKDAY_TO_CRON[w]).join(",");
      return `${m} ${h} * * ${dow}`;
    }
    case "monthly": {
      const dom = clamp(parts.dayOfMonth, 1, 31, 1);
      return `${m} ${h} ${dom} * *`;
    }
    case "custom":
      return (parts.raw ?? "").trim() || "0 9 * * *";
  }
  // 无法达到——以上开关已详尽无遗地超过 CronPreset.
  return (parts.raw ?? "").trim() || "0 9 * * *";
}

function isStar(field: string): boolean {
  return field === "*";
}

function isSimpleDowList(field: string): boolean {
  return field.split(",").every((tok) => /^[0-7]$/.test(tok));
}

export function parseCron(cron: string): {
  preset: CronPreset;
  parts: CronParts;
} {
  const expr = cron.trim();
  const fields = expr.split(/\s+/);
  if (fields.length !== 5) {
    return { preset: "custom", parts: { raw: expr } };
  }
  // fields.length \\ 5 上面已经验证，所以每个索引都是定义的。
  const mF = fields[0]!;
  const hF = fields[1]!;
  const domF = fields[2]!;
  const monF = fields[3]!;
  const dowF = fields[4]!;
  const numMinute = /^\d+$/.test(mF);
  const numHour = /^\d+$/.test(hF);
  const numDom = /^\d+$/.test(domF);
  const stars = isStar(domF) && isStar(monF);

  // 小时:"M * * * *"
  if (numMinute && isStar(hF) && stars && isStar(dowF)) {
    return { preset: "hourly", parts: { minute: Number(mF) } };
  }
  // 每日:"M H * *"("M H *") 日报:"M H * *"
  if (numMinute && numHour && stars && isStar(dowF)) {
    return {
      preset: "daily",
      parts: { minute: Number(mF), hour: Number(hF) },
    };
  }
  // 周刊:"M H * DOW "(仅单位数的简单逗号列表)
  if (
    numMinute &&
    numHour &&
    isStar(domF) &&
    isStar(monF) &&
    !isStar(dowF) &&
    isSimpleDowList(dowF)
  ) {
    const parsed = dowF
      .split(",")
      .map((tok) => CRON_TO_WEEKDAY[tok])
      .filter((w): w is Weekday => Boolean(w));
    const ordered = orderedWeekdays(parsed);
    if (ordered.length > 0) {
      return {
        preset: "weekly",
        parts: { minute: Number(mF), hour: Number(hF), weekdays: ordered },
      };
    }
  }
  // 月度:"M H DOM *"
  if (numMinute && numHour && numDom && isStar(monF) && isStar(dowF)) {
    return {
      preset: "monthly",
      parts: { minute: Number(mF), hour: Number(hF), dayOfMonth: Number(domF) },
    };
  }
  return { preset: "custom", parts: { raw: expr } };
}

export function describeSchedule(
  state: ScheduleFormState,
  locale: ScheduleLocale,
): string {
  const tz = state.timezone;
  const zh = locale === "zh";

  if (state.scheduleType === "once") {
    const runAt = (state.runAtLocal ?? "").replace("T", " ");
    return zh ? `单次 ${runAt} (${tz})` : `Once at ${runAt} (${tz})`;
  }

  if (state.scheduleType === "interval") {
    const amount = state.intervalAmount ?? 1;
    const unit = state.intervalUnit ?? "minutes";
    if (zh) {
      // "每分钟" / "每小时", never "每 1 分钟".
      if (unit === "hours") {
        return amount === 1 ? "每小时" : `每 ${amount} 小时`;
      }
      if (unit === "seconds") {
        return amount === 1 ? "每秒" : `每 ${amount} 秒`;
      }
      return amount === 1 ? "每分钟" : `每 ${amount} 分钟`;
    }
    if (unit === "hours") {
      return amount === 1 ? "Every hour" : `Every ${amount} hours`;
    }
    if (unit === "seconds") {
      return amount === 1 ? "Every second" : `Every ${amount} seconds`;
    }
    return amount === 1 ? "Every minute" : `Every ${amount} minutes`;
  }

  const parts = state.parts ?? {};
  const hhmm = `${pad2(parts.hour ?? 0)}:${pad2(parts.minute ?? 0)}`;

  switch (state.preset) {
    case "hourly": {
      const minute = parts.minute ?? 0;
      return zh
        ? `每小时第 ${minute} 分钟 (${tz})`
        : `Every hour at :${pad2(minute)} (${tz})`;
    }
    case "daily":
      return zh ? `每天 ${hhmm} (${tz})` : `Every day at ${hhmm} (${tz})`;
    case "weekly": {
      const ordered = orderedWeekdays(parts.weekdays);
      if (ordered.length === 0) {
        return zh ? `每天 ${hhmm} (${tz})` : `Every day at ${hhmm} (${tz})`;
      }
      if (zh) {
        const names = ordered.map((w) => ZH_WEEKDAY[w]).join("、");
        return `每周 ${names} ${hhmm} (${tz})`;
      }
      const names = ordered.map((w) => EN_WEEKDAY[w]).join(", ");
      return `Every ${names} at ${hhmm} (${tz})`;
    }
    case "monthly": {
      const dom = parts.dayOfMonth ?? 1;
      return zh
        ? `每月 ${dom} 日 ${hhmm} (${tz})`
        : `On day ${dom} of every month at ${hhmm} (${tz})`;
    }
    case "custom":
      return zh
        ? `自定义: ${parts.raw ?? ""} (${tz})`
        : `Custom: ${parts.raw ?? ""} (${tz})`;
  }
  // 无法达到——切换是详尽无遗的 CronPreset.
  return zh ? `自定义 (${tz})` : `Custom (${tz})`;
}

const MON_TO_FRI: Weekday[] = ["mon", "tue", "wed", "thu", "fri"];

/**
 * `parseCron` 加上周日范围("0·9 * * 1-5
 * "),经常写作智能体。 显示只:表单保留 `parseCron`,
 * 因此编辑这样的任务仍然显示为自定义的表达，而不是重写。
 */
function parseDisplayCron(cron: string): {
  preset: CronPreset;
  parts: CronParts;
} {
  const parsed = parseCron(cron);
  if (parsed.preset !== "custom") {
    return parsed;
  }
  const fields = cron.split(/\s+/);
  const [m, h, dom, mon, dow] = fields;
  if (
    fields.length !== 5 ||
    !m ||
    !h ||
    !dow ||
    !/^\d+$/.test(m) ||
    !/^\d+$/.test(h) ||
    dom !== "*" ||
    mon !== "*" ||
    !/^[0-7](-[0-7])?(,[0-7](-[0-7])?)*$/.test(dow)
  ) {
    return parsed;
  }
  const days = new Set<Weekday>();
  for (const token of dow.split(",")) {
    const [start, end = start] = token.split("-").map(Number);
    if (start === undefined || end === undefined || end < start) {
      return parsed;
    }
    for (let day = start; day <= end; day++) {
      const weekday = CRON_TO_WEEKDAY[String(day)];
      if (weekday) days.add(weekday);
    }
  }
  return {
    preset: "weekly",
    parts: {
      minute: Number(m),
      hour: Number(h),
      weekdays: orderedWeekdays([...days]),
    },
  };
}

function isWeekdays(days: Weekday[] | undefined): boolean {
  const ordered = orderedWeekdays(days);
  return (
    ordered.length === MON_TO_FRI.length &&
    ordered.every((day, index) => day === MON_TO_FRI[index])
  );
}

export type TaskScheduleDescription = {
  /** 可读文本用于默认视图。 永远不要设置一个克龙字符串或存储的间隔 UTC。 */
  text: string;
  /** cron 表达式，仅用于工具提示。 null 用于其他调度类型。 */
  raw: string | null;
};

/**
 * 可读的被保存任务时间表:"周日09:00(亚洲/上海)","
 * 每30分钟"(间隔带无区),"一去不复返","一去不复返"等。
 * 无预设匹配的克龙会读作"Custom scherent (tz)";表达式
 * 本身只在 `raw`. Pass `time` (即
 * `t.scheduledTasks.time` 标签)中返回，以获得一次性任务的相对天数。没
 * 有它们，时间读作平日("Oct 7:09:00"),从不读作 ISO 值。
 */
export function describeTaskSchedule(
  task: Pick<ScheduledTask, "schedule_type" | "schedule_spec" | "timezone">,
  locale: string,
  options: { time?: TaskTimeLabels; now?: Date } = {},
): TaskScheduleDescription {
  const lang: ScheduleLocale = locale.toLowerCase().startsWith("zh")
    ? "zh"
    : "en";
  const zh = lang === "zh";
  const spec = task.schedule_spec;
  const timezone = displayTimeZone(task);

  if (task.schedule_type === "interval") {
    const seconds =
      typeof spec.every_seconds === "number" ? spec.every_seconds : 0;
    if (Number.isInteger(seconds) && seconds > 0 && seconds % 86400 === 0) {
      // 整天的间隔应按天展示，例如 “每天” 或 “Every 2 days”。
      const days = seconds / 86400;
      let text = days === 1 ? "Every day" : `Every ${days} days`;
      if (zh) {
        text = days === 1 ? "每天" : `每 ${days} 天`;
      }
      return { text, raw: null };
    }
    const { amount, unit } = secondsToInterval(seconds);
    return {
      text: describeSchedule(
        {
          scheduleType: "interval",
          intervalAmount: amount,
          intervalUnit: unit,
          timezone,
        },
        lang,
      ),
      raw: null,
    };
  }

  if (task.schedule_type === "once") {
    const runAt =
      typeof spec.run_at === "string"
        ? onceRunAtInstant(spec.run_at, timezone)
        : "";
    const when = options.time
      ? formatTaskTime(runAt, {
          timeZone: timezone,
          locale,
          labels: options.time,
          now: options.now,
        })
      : formatTaskDateTime(runAt, {
          timeZone: timezone,
          locale,
          now: options.now,
        });
    return {
      text: zh ? `单次，${when} (${timezone})` : `Once, ${when} (${timezone})`,
      raw: null,
    };
  }

  const cron = typeof spec.cron === "string" ? spec.cron.trim() : "";
  const { preset, parts } = parseDisplayCron(cron);
  if (preset === "custom") {
    return {
      text: zh ? `自定义时间 (${timezone})` : `Custom schedule (${timezone})`,
      raw: cron,
    };
  }
  if (preset === "weekly" && isWeekdays(parts.weekdays)) {
    const hhmm = `${pad2(parts.hour ?? 0)}:${pad2(parts.minute ?? 0)}`;
    return {
      text: zh
        ? `工作日 ${hhmm} (${timezone})`
        : `Weekdays at ${hhmm} (${timezone})`,
      raw: cron,
    };
  }
  return {
    text: describeSchedule(
      { scheduleType: "cron", preset, parts, timezone },
      lang,
    ),
    raw: cron,
  };
}

/**
 * 将日期时间- 本地墙值( 以 `timezone` 来解释) 转
 * 换为 a UTC ISO 字符串。 匹配调度器 's ZoneInfo
 * (倍=0) 读取: 使用重复时间的第一次出现， 并使用
 * 过渡前的相抵以跳过的时间。 Forum 校验拒绝单独跳过的时间。
 */
export function zonedLocalToUtcIso(
  localValue: string,
  timezone: string,
): string {
  const [date, time] = localValue.split("T");
  const [y, mo, d] = (date ?? "").split("-").map(Number);
  const [h, mi] = (time ?? "00:00").split(":").map(Number);
  const refMs = Date.UTC(y ?? 1970, (mo ?? 1) - 1, d ?? 1, h ?? 0, mi ?? 0);
  // 查看可能的过渡的两侧， 包括半小时轮
  // 班和跳过日历日。 迭接一个相抵猜数可
  // 以偏差或一次重复的第二次发生时算出。
  const dayMs = 24 * 60 * 60 * 1000;
  const before = tzOffsetMs(timezone, new Date(refMs - dayMs));
  const after = tzOffsetMs(timezone, new Date(refMs + dayMs));
  const candidates = [...new Set([refMs - before, refMs - after])].sort(
    (a, b) => a - b,
  );
  const utcMs =
    candidates.find(
      (candidate) =>
        candidate + tzOffsetMs(timezone, new Date(candidate)) === refMs,
    ) ?? Math.max(...candidates);
  const utc = new Date(utcMs);
  return `${utc.getUTCFullYear()}-${pad2(utc.getUTCMonth() + 1)}-${pad2(
    utc.getUTCDate(),
  )}T${pad2(utc.getUTCHours())}:${pad2(utc.getUTCMinutes())}:${pad2(
    utc.getUTCSeconds(),
  )}+00:00`;
}

/**
 * 反向反向 `zonedLocalToUtcIso`: 使存储的 UTC ISO 作为日期时间- 本
 * 地墙值 ("YYYY-MM-DDTHH:mm"),在 `timezone`。编辑一次性任务时使用。
 */
export function utcToZonedLocalInput(iso: string, timezone: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return "";
  }
  const offsetMs = tzOffsetMs(timezone, d);
  const local = new Date(d.getTime() + offsetMs);
  return `${local.getUTCFullYear()}-${pad2(local.getUTCMonth() + 1)}-${pad2(
    local.getUTCDate(),
  )}T${pad2(local.getUTCHours())}:${pad2(local.getUTCMinutes())}`;
}

/**
 * 一次性任务存储的瞬间 `run_at`. 聊天所创建的任务保存
 * `run_at` 如同智能体发送的一样，通常为一时无偏移的时间("
 * 2026-10-07T09:00"),意思是任务所在区域，服务器读取的方式与它相
 * 同。用 `new Date()` 读取它会取而代之的是取景者所在区域。
 * 带有抵消值的数值已经是瞬间，返回时不变。
 * 赤裸出日期("2026-10-07")是任务区的午夜，正如服务器
 * 的 `datetime.fromisoformat` 所读。它
 * 被比对了第一个，因为它的后行"-07"会通过一个 UTC 相抵。
 */
export function onceRunAtInstant(runAt: string, timezone: string): string {
  const value = runAt.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    try {
      return zonedLocalToUtcIso(`${value}T00:00`, timezone || "UTC");
    } catch {
      return value;
    }
  }
  if (!value || /(?:Z|[+-]\d{2}(?::?\d{2})?)$/i.test(value)) {
    return value;
  }
  const local = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(value);
  if (!local) {
    return value;
  }
  try {
    return zonedLocalToUtcIso(`${local[1]}T${local[2]}`, timezone || "UTC");
  } catch {
    return value;
  }
}

/** 验证分微精度 YYYY - MM - DDTHH:mm输入。无效或跳过壁回取时间 null. */
export function validZonedLocalToUtcIso(
  localValue: string,
  timezone: string,
): string | null {
  try {
    const iso = zonedLocalToUtcIso(localValue, timezone);
    return utcToZonedLocalInput(iso, timezone) === localValue ? iso : null;
  } catch {
    return null;
  }
}

/**
 * 编辑后墙值的瞬间开始于 `stored`. 微精的
 * 墙上时间不能保留秒或命名后一瞬间重复 DST 倒倒
 * 数)小时，所以虽然它仍然显示 `stored` 所
 * 存储的瞬间被保留。否则它读作 `timezone`
 * `validZonedLocalToUtcIso`.
 */
export function editedZonedLocalToUtcIso(
  localValue: string,
  timezone: string,
  stored: string | null | undefined,
): string | null {
  if (stored && utcToZonedLocalInput(stored, timezone) === localValue) {
    return stored;
  }
  return validZonedLocalToUtcIso(localValue, timezone);
}

function tzOffsetMs(timezone: string, date: Date): number {
  const tzParts = formatParts(timezone, date);
  const utcParts = formatParts("UTC", date);
  const tzMs = toUtcMs(tzParts);
  const utcMs = toUtcMs(utcParts);
  // >0指时区壁钟在 UTC UTC 之东)前。
  return tzMs - utcMs;
}

function formatParts(timezone: string, date: Date): Record<string, number> {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).formatToParts(date);
  const out: Record<string, number> = {};
  for (const p of parts) {
    out[p.type] = Number(p.value);
  }
  return out;
}

function toUtcMs(p: Record<string, number>): number {
  return Date.UTC(
    p.year ?? 1970,
    (p.month ?? 1) - 1,
    p.day ?? 1,
    p.hour ?? 0,
    p.minute ?? 0,
    p.second ?? 0,
  );
}
