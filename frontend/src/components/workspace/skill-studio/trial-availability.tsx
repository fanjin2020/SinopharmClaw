import { useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";

import {
  api,
  type Context,
  type Draft,
  type Published,
  type Step,
  type Trial,
} from "./api";
import { monthCount, periodLabel, shiftMonth } from "./trial-period";

const stateLabel = {
  closed: "已关账",
  pending: "待结账",
  unknown: "关账状态未知",
};
type State = keyof typeof stateLabel;
export type Availability = {
  state: State;
  latest_closed: string | null;
  periods: {
    month: string;
    baseline: boolean;
    state: State;
    metrics: { name: string; state: State }[];
  }[];
};
type Input = {
  published?: Published;
  record?: Draft;
  steps?: Step[];
  trial: Trial;
};
type Period = Pick<Trial, "month" | "end_month" | "comparison">;
type SelectPeriod = (month: string, endMonth: string) => void;

function requestBody({ published, record, steps, trial }: Input) {
  if (
    !monthCount(trial.month, trial.end_month) ||
    (trial.comparison && trial.month.startsWith("1900"))
  )
    return;
  // 只传核验当前范围需要的条件。草稿中的对账金额和模拟身份都不能带入预检。
  const scope: Trial = {
    mode: "live",
    perspective: "self",
    month: trial.month,
    ...(trial.end_month ? { end_month: trial.end_month } : {}),
    comparison: trial.comparison,
    companies: [...trial.companies].sort(),
  };
  if (published)
    return {
      skill_id: published.id,
      agent_id: published.agent_id,
      revision: published.revision,
      trial: scope,
    };
  if (record)
    return { skill_id: record.id, revision: record.revision, trial: scope };
  if (steps?.length) return { steps, trial: scope };
}

function hasEvidence(data: Availability, trial: Period) {
  const count = monthCount(trial.month, trial.end_month);
  const offset = trial.comparison === "同比" ? -12 : -count;
  return (
    count > 0 &&
    Array.isArray(data?.periods) &&
    Object.hasOwn(stateLabel, data.state) &&
    (data.latest_closed === null ||
      (typeof data.latest_closed === "string" &&
        monthCount(
          shiftMonth(data.latest_closed, 1 - count),
          data.latest_closed,
        ) === count)) &&
    data.periods.length === count * (trial.comparison ? 2 : 1) &&
    data.periods.every((period, index) => {
      // 统计月在前，基期在后。即使同一个月同时出现，也要分别核验。
      const baseline = index >= count;
      return (
        period?.baseline === baseline &&
        period.month ===
          shiftMonth(trial.month, (index % count) + (baseline ? offset : 0)) &&
        Object.hasOwn(stateLabel, period.state) &&
        (data.state !== "closed" || period.state === "closed") &&
        Array.isArray(period.metrics) &&
        (period.state !== "closed" || period.metrics.length > 0) &&
        period.metrics.every(
          (metric) =>
            typeof metric?.name === "string" &&
            Object.hasOwn(stateLabel, metric.state) &&
            (period.state !== "closed" || metric.state === "closed"),
        )
      );
    })
  );
}

export function useTrialAvailability(root: Context["root"], input?: Input) {
  const [attempt, setAttempt] = useState(0);
  const serialized = input && JSON.stringify(requestBody(input));
  // 依据请求内容去重。再次切回原条件时也必须获得新的请求标识，不能复用旧授权结论。
  const request = useMemo(
    () =>
      serialized
        ? {
            root,
            attempt,
            body: JSON.parse(serialized) as NonNullable<
              ReturnType<typeof requestBody>
            >,
          }
        : undefined,
    [root, serialized, attempt],
  );
  const [reply, setReply] = useState<{
    request: typeof request;
    result: Availability | null;
  }>();
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void (async () => {
        try {
          const data = await api<Availability>(
            `${request.root}/availability`,
            request.body,
            controller.signal,
          );
          if (!controller.signal.aborted)
            setReply({
              request,
              result: hasEvidence(data, request.body.trial) ? data : null,
            });
        } catch {
          if (!controller.signal.aborted) setReply({ request, result: null });
        }
      })();
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [request]);
  return {
    result: request && reply?.request === request ? reply.result : undefined,
    retry: () => setAttempt((n) => n + 1),
    enabled: !!request,
  };
}

export function TrialAvailability({
  context,
  onSelect,
  ...input
}: Input & {
  context: Context;
  onSelect: SelectPeriod;
}) {
  const { result, retry, enabled } = useTrialAvailability(context.root, input);
  if (!enabled) return null;
  return (
    <AvailabilityNotice
      result={result}
      retry={retry}
      busy={context.busy}
      trial={input.trial}
      onSelect={onSelect}
    />
  );
}

// 聊天追问沿用确认接口返回的预检，不额外发起请求。
export function AvailabilityNotice({
  result: data,
  trial,
  busy,
  onSelect,
  retry,
}: {
  result: Availability | null | undefined;
  trial: Period;
  busy: boolean;
  onSelect: SelectPeriod;
  retry?: () => void;
}) {
  if (data === undefined)
    return (
      <p role="status" className="text-muted-foreground">
        正在核验所选期间…
      </p>
    );
  const result = data && hasEvidence(data, trial) ? data : null;
  const { month, end_month: end, comparison } = trial;
  const count = monthCount(month, end);
  const latest = result?.latest_closed;
  const first = latest && shiftMonth(latest, 1 - count);
  const state = result?.state ?? "unknown";
  const issues =
    result?.periods.filter((period) => period.state !== "closed") ?? [];
  return (
    <section
      aria-label="期间预检"
      className="bg-muted/40 space-y-2 rounded-lg p-3"
    >
      <div className="flex flex-wrap items-center gap-2">
        <p role="status">
          {periodLabel(month, end)}
          {comparison ? " 及" + comparison + "基期" : ""} · {stateLabel[state]}
          {result === null && "。预检未完成，请核对版本和授权后重试。"}
        </p>
        {latest &&
          first &&
          latest !== shiftMonth(month, count - 1) &&
          monthCount(first, latest) === count && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => onSelect(first, count > 1 ? latest : "")}
            >
              使用最新已关账期间（{periodLabel(first, latest)}）
            </Button>
          )}
        {retry && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={retry}
          >
            重新核验
          </Button>
        )}
      </div>
      {issues.length > 0 && (
        <ul className="max-h-36 space-y-1 overflow-auto">
          {issues.map((period) => (
            <li key={String(period.baseline) + period.month}>
              {period.baseline ? "基期" : "统计月"} {period.month} ·{" "}
              {stateLabel[period.state]}
              {period.metrics
                .map((m) => " · " + m.name + " " + stateLabel[m.state])
                .join("")}
            </li>
          ))}
        </ul>
      )}
      {state === "pending" && (
        <p className="text-muted-foreground">
          可保留所选期间执行，待结账项会单独标注，不会补零。
        </p>
      )}
    </section>
  );
}
