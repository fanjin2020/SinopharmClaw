"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useI18n } from "@/core/i18n/hooks";
import {
  describeSchedule,
  clampIntervalAmount,
  intervalToSeconds,
  maxIntervalAmount,
  minIntervalAmount,
  onceRunAtInstant,
  pad2,
  parseCron,
  secondsToInterval,
  serializeCron,
  utcToZonedLocalInput,
  WEEKDAYS,
  validZonedLocalToUtcIso,
  type CronParts,
  type CronPreset,
  type IntervalUnit,
  type ScheduleLocale,
  type ScheduleType,
  type Weekday,
} from "@/core/scheduled-tasks/cron";
import { browserTimeZone } from "@/core/scheduled-tasks/format";
import { useCommittedRef } from "@/core/use-committed-value";

export type ScheduleValue = {
  schedule_type: ScheduleType;
  schedule_spec: { cron?: string; run_at?: string; every_seconds?: number };
  timezone: string;
};

function parseInitialInterval(spec: { every_seconds?: number }): {
  amount: number;
  unit: IntervalUnit;
} {
  const raw = spec.every_seconds;
  if (typeof raw === "number" && Number.isInteger(raw) && raw > 0) {
    return secondsToInterval(raw);
  }
  return { amount: 60, unit: "minutes" };
}

const PRESETS: CronPreset[] = [
  "hourly",
  "daily",
  "weekly",
  "monthly",
  "custom",
];

const FALLBACK_TIMEZONES = [
  "UTC",
  "Asia/Shanghai",
  "Asia/Tokyo",
  "Asia/Singapore",
  "Europe/London",
  "Europe/Berlin",
  "America/New_York",
  "America/Chicago",
  "America/Los_Angeles",
];

function timezoneOptions(): string[] {
  const supported = (
    Intl as unknown as {
      supportedValuesOf?: (key: string) => string[] | undefined;
    }
  ).supportedValuesOf?.("timeZone");
  if (Array.isArray(supported) && supported.length > 0) {
    return supported;
  }
  return FALLBACK_TIMEZONES;
}

const TIMEZONE_OPTIONS = timezoneOptions();

export function ScheduledTaskScheduleInput({
  initial,
  onChange,
  scheduleTypeLocked = false,
  minIntervalSeconds,
}: {
  initial: ScheduleValue;
  onChange: (value: ScheduleValue) => void;
  scheduleTypeLocked?: boolean;
  /** 间隔的服务器层 `/api/features`;未知时的默认。 */
  minIntervalSeconds?: number;
}) {
  const { t, locale } = useI18n();
  const schedLocale: ScheduleLocale = locale.startsWith("zh") ? "zh" : "en";
  const labels = t.scheduledTasks;

  const [scheduleType, setScheduleType] = useState<ScheduleType>(
    initial.schedule_type,
  );
  const [preset, setPreset] = useState<CronPreset>(
    () => parseCron(initial.schedule_spec.cron ?? "0 9 * * *").preset,
  );
  const [parts, setParts] = useState<CronParts>(
    () => parseCron(initial.schedule_spec.cron ?? "0 9 * * *").parts,
  );
  const [timezone, setTimezone] = useState<string>(
    () => initial.timezone || browserTimeZone(),
  );
  const [runAtLocal, setRunAtLocal] = useState<string>(
    initial.schedule_type === "once" && initial.schedule_spec.run_at
      ? utcToZonedLocalInput(
          onceRunAtInstant(initial.schedule_spec.run_at, timezone),
          timezone,
        )
      : "",
  );

  // 分钟精度墙时间不能保留秒数或识别重复时间
  // DST 的后发时间。在任务调度字段匹配时，
  // 保持挂载任务的原始瞬间，即使母进程通过初
  // 始编辑回放。任务切换器会用密钥重挂此组件。
  const [initialOnce] = useState(() =>
    initial.schedule_type === "once" && initial.schedule_spec.run_at
      ? {
          runAt: initial.schedule_spec.run_at,
          local: runAtLocal,
          timezone,
        }
      : null,
  );
  const initialInterval = parseInitialInterval(initial.schedule_spec);
  const [intervalAmount, setIntervalAmount] = useState(initialInterval.amount);
  const [intervalAmountText, setIntervalAmountText] = useState(
    String(initialInterval.amount),
  );
  const [intervalUnit, setIntervalUnit] = useState<IntervalUnit>(
    initialInterval.unit,
  );
  const [intervalEdited, setIntervalEdited] = useState(false);

  const onceRunAt = runAtLocal
    ? validZonedLocalToUtcIso(runAtLocal, timezone)
    : null;
  const invalidOnceTime = scheduleType === "once" && !!runAtLocal && !onceRunAt;

  // 以回放方式保存最新 onChange, 以便以下效果不
  // 取决于它。 这避免了重发回放循环: 如果母体通过内线
  // onChange ( 每个输入新引用), 则直接重新
  // 点出每次渲染和调用 onChange 的效果， 循环。
  const onChangeRef = useCommittedRef(onChange);

  // 发送每个更改， 包括挂载。 挂载时， 父程序
  // 会与浏览器检测到的时区和被扫描的克通同步，
  // 因此所提交的值总是与用户在预览中看到的匹配。
  useEffect(() => {
    if (scheduleType === "once") {
      const unchanged =
        runAtLocal === initialOnce?.local && timezone === initialOnce.timezone;
      const runAt = unchanged ? initialOnce.runAt : onceRunAt;
      onChangeRef.current({
        schedule_type: "once",
        schedule_spec: runAt ? { run_at: runAt } : {},
        timezone,
      });
      return;
    }
    if (scheduleType === "interval") {
      // 现有 API - 批准的间隔可能低于默认 UI 下限。
      // 在编辑/复制时保留其粗略性，直到明确更
      // 改数量或单位。服务器拥有可配置最小值。
      const amount = intervalEdited
        ? clampIntervalAmount(intervalAmount, intervalUnit, minIntervalSeconds)
        : intervalAmount;
      onChangeRef.current({
        schedule_type: "interval",
        schedule_spec: {
          every_seconds: intervalToSeconds(amount, intervalUnit),
        },
        timezone,
      });
      return;
    }
    const cron =
      preset === "custom" ? (parts.raw ?? "") : serializeCron(preset, parts);
    onChangeRef.current({
      schedule_type: "cron",
      schedule_spec: cron ? { cron } : {},
      timezone,
    });
  }, [
    onChangeRef,
    scheduleType,
    preset,
    parts,
    onceRunAt,
    runAtLocal,
    timezone,
    initialOnce,
    intervalAmount,
    intervalUnit,
    intervalEdited,
    minIntervalSeconds,
  ]);

  function updateParts(patch: Partial<CronParts>) {
    setParts((prev) => ({ ...prev, ...patch }));
  }

  function changePreset(next: CronPreset) {
    setParts((prev) => {
      const merged = { ...prev };
      if (next === "weekly" && (merged.weekdays ?? []).length === 0) {
        merged.weekdays = ["mon"];
      }
      if (next === "monthly" && merged.dayOfMonth == null) {
        merged.dayOfMonth = 1;
      }
      if (next === "custom" && preset !== "custom") {
        // 打开当前时刻表，不做每日回退或更老的草稿。
        merged.raw = serializeCron(preset, prev);
      }
      return merged;
    });
    setPreset(next);
  }

  function toggleWeekday(w: Weekday) {
    setParts((prev) => {
      const set = new Set(prev.weekdays ?? []);
      if (set.has(w)) {
        if (set.size <= 1) {
          return prev;
        }
        set.delete(w);
      } else {
        set.add(w);
      }
      return { ...prev, weekdays: WEEKDAYS.filter((d) => set.has(d)) };
    });
  }

  const preview = describeSchedule(
    {
      scheduleType,
      preset,
      parts,
      runAtLocal,
      intervalAmount,
      intervalUnit,
      timezone,
    },
    schedLocale,
  );

  return (
    <div className="flex flex-col gap-2" data-testid="schedule-input">
      {!scheduleTypeLocked && (
        <div className="flex flex-wrap gap-2">
          <Button
            variant={scheduleType === "cron" ? "default" : "outline"}
            size="sm"
            aria-pressed={scheduleType === "cron"}
            onClick={() => setScheduleType("cron")}
          >
            {labels.scheduleType.cron}
          </Button>
          <Button
            variant={scheduleType === "once" ? "default" : "outline"}
            size="sm"
            aria-pressed={scheduleType === "once"}
            onClick={() => setScheduleType("once")}
          >
            {labels.scheduleType.once}
          </Button>
          <Button
            variant={scheduleType === "interval" ? "default" : "outline"}
            size="sm"
            aria-pressed={scheduleType === "interval"}
            onClick={() => setScheduleType("interval")}
          >
            {labels.scheduleType.interval}
          </Button>
        </div>
      )}

      {scheduleType === "cron" ? (
        <>
          <Select
            value={preset}
            onValueChange={(v) => changePreset(v as CronPreset)}
          >
            <SelectTrigger
              aria-label={labels.preset.label}
              className="w-full"
              data-testid="schedule-preset"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PRESETS.map((p) => (
                <SelectItem key={p} value={p}>
                  {labels.preset[p]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {preset === "hourly" && (
            <Input
              type="number"
              min={0}
              max={59}
              value={parts.minute ?? 0}
              onChange={(e) => updateParts({ minute: Number(e.target.value) })}
              aria-label={labels.fields.minute}
            />
          )}

          {(preset === "daily" ||
            preset === "weekly" ||
            preset === "monthly") && (
            <Input
              type="time"
              value={`${pad2(parts.hour ?? 9)}:${pad2(parts.minute ?? 0)}`}
              onChange={(e) => {
                const [h, m] = e.target.value.split(":").map(Number);
                updateParts({ hour: h, minute: m });
              }}
              aria-label={labels.fields.time}
            />
          )}

          {preset === "weekly" && (
            <div className="flex flex-wrap gap-1">
              <span className="text-muted-foreground w-full text-sm">
                {labels.fields.weekday}
              </span>
              {WEEKDAYS.map((w) => {
                const active = (parts.weekdays ?? []).includes(w);
                return (
                  <Button
                    key={w}
                    variant={active ? "default" : "outline"}
                    size="sm"
                    onClick={() => toggleWeekday(w)}
                    aria-pressed={active}
                  >
                    {labels.weekdays[w]}
                  </Button>
                );
              })}
            </div>
          )}

          {preset === "monthly" && (
            <Input
              type="number"
              min={1}
              max={31}
              value={parts.dayOfMonth ?? 1}
              onChange={(e) =>
                updateParts({ dayOfMonth: Number(e.target.value) })
              }
              aria-label={labels.fields.dayOfMonth}
            />
          )}

          {preset === "custom" && (
            <div className="flex flex-col gap-1">
              <Input
                value={parts.raw ?? ""}
                onChange={(e) => updateParts({ raw: e.target.value })}
                placeholder={labels.fields.cronPlaceholder}
                aria-label={labels.fields.cron}
              />
              <a
                href="https://crontab.guru/"
                target="_blank"
                rel="noreferrer"
                className="text-muted-foreground text-xs hover:underline"
              >
                {labels.cronHelp} ↗
              </a>
            </div>
          )}
        </>
      ) : scheduleType === "interval" ? (
        <div className="flex gap-2">
          <Input
            type="number"
            min={minIntervalAmount(intervalUnit, minIntervalSeconds)}
            max={maxIntervalAmount(intervalUnit)}
            value={intervalAmountText}
            onChange={(e) => {
              // 不要夹住每根键盘:打出90字就会变成9->60,
              // 然后是600。Emit/blur仍然在使用下一层。
              const raw = e.target.value;
              setIntervalEdited(true);
              setIntervalAmountText(raw);
              const next = Number(raw);
              if (!Number.isInteger(next) || next <= 0) {
                return;
              }
              setIntervalAmount(next);
            }}
            onBlur={() => {
              if (!intervalEdited) return;
              const next = clampIntervalAmount(
                Number(intervalAmountText),
                intervalUnit,
                minIntervalSeconds,
              );
              setIntervalAmount(next);
              setIntervalAmountText(String(next));
            }}
            aria-label={labels.fields.intervalAmount}
          />
          <Select
            value={intervalUnit}
            onValueChange={(value) => {
              const unit = value as IntervalUnit;
              setIntervalEdited(true);
              setIntervalUnit(unit);
              const next = clampIntervalAmount(
                intervalAmount,
                unit,
                minIntervalSeconds,
              );
              setIntervalAmount(next);
              setIntervalAmountText(String(next));
            }}
          >
            <SelectTrigger
              aria-label={labels.fields.intervalUnit}
              className="w-36"
              data-testid="schedule-interval-unit"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="seconds">
                {labels.fields.intervalUnitSeconds}
              </SelectItem>
              <SelectItem value="minutes">
                {labels.fields.intervalUnitMinutes}
              </SelectItem>
              <SelectItem value="hours">
                {labels.fields.intervalUnitHours}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
      ) : (
        <Input
          type="datetime-local"
          value={runAtLocal}
          onChange={(e) => setRunAtLocal(e.target.value)}
          aria-label={labels.fields.runAt}
          aria-invalid={invalidOnceTime}
        />
      )}

      <Select value={timezone} onValueChange={setTimezone}>
        <SelectTrigger
          aria-label={labels.fields.timezone}
          className="w-full"
          data-testid="schedule-timezone"
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {TIMEZONE_OPTIONS.map((tzOption) => (
            <SelectItem key={tzOption} value={tzOption}>
              {tzOption}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      {invalidOnceTime && (
        <p role="alert" className="text-destructive text-sm">
          {labels.fields.invalidRunAt}
        </p>
      )}
      <div
        className="text-muted-foreground text-sm"
        data-testid="schedule-preview"
      >
        {preview}
      </div>
      {scheduleType === "interval" &&
        (intervalUnit === "seconds" ||
          minIntervalAmount(intervalUnit, minIntervalSeconds) > 1) && (
          <div
            className="text-muted-foreground text-xs"
            data-testid="schedule-interval-min-hint"
          >
            {labels.fields.intervalMinHint.replace(
              "{n}",
              String(minIntervalAmount("seconds", minIntervalSeconds)),
            )}
          </div>
        )}
    </div>
  );
}
