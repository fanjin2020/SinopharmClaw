import { useLayoutEffect, useRef, useState } from "react";

import { GatewayApiError } from "@/core/api/errors";

import {
  api,
  download,
  type Case,
  type Context,
  type Draft,
  type Published,
  type Result,
  type Trial,
} from "./api";
import type { Baseline } from "./balance";

export function liveTrial(
  month: string,
  end: string,
  comparison: Trial["comparison"],
  companies: string[],
): Trial {
  return {
    month,
    ...(end ? { end_month: end } : {}),
    ...(comparison ? { comparison } : {}),
    companies,
    mode: "live",
    perspective: "self",
  };
}

// 固定公司时还要核对服务端实际返回的公司集合，防止错配结果被用于下载。
function matchesTrial(trial: Trial, reply: Result, revision?: number) {
  return (
    reply.mode === trial.mode &&
    (reply.revision === undefined || reply.revision === revision) &&
    (!trial.companies.length ||
      (reply.companies.length === trial.companies.length &&
        trial.companies.every((code) => reply.companies.includes(code))))
  );
}

function issueText(error: unknown) {
  if (error instanceof GatewayApiError) {
    if (error.status === 403 || error.status === 404)
      return "当前技能或公司范围不可用。请重新核对授权和技能版本，保留所需公司后重试。";
    if (error.status === 409)
      return "版本或授权已变化。请刷新可用范围，核对当前版本后重新试跑。";
    if (error.status === 422)
      return "请检查期间、指标版本和对账基准。每个回归月的同一指标、分组只能有一条独立基准。";
  }
  return "当前未完成查询，请稍后按原条件重试。";
}

type Snapshot = {
  path: string;
  scope: string;
  trial: Trial;
  result: Result;
  regression: boolean;
};

export type TrialExecution = {
  context: Context;
  restored?: { trial: Trial; result: Result };
  record?: Draft;
  published?: Published;
  saveForTrial?: () => Promise<Draft>;
  cases?: Case[];
  onPassed?: (passed: boolean) => void;
};

export function useTrialExecution({
  context,
  restored,
  record,
  published,
  saveForTrial,
  cases = [],
  onPassed,
  trial,
  perspective,
  baselines,
}: TrialExecution & {
  trial: Trial;
  perspective: string;
  baselines: Baseline[];
}) {
  const { root, run } = context;
  const {
    month: period,
    end_month: end = "",
    comparison,
    companies: codes,
  } = trial;
  const path = published
    ? (`${root}/published/${published.agent_id}/${published.id}` as const)
    : record
      ? (`${root}/drafts/${encodeURIComponent(record.id)}/${record.revision}` as const)
      : "";
  const scopeFor = (form: Trial) =>
    JSON.stringify([root, published?.revision, form, perspective]);
  const scope = scopeFor(trial);
  const [snapshot, setSnapshot] = useState<Snapshot | undefined>(() =>
    restored &&
    matchesTrial(restored.trial, restored.result, published?.revision)
      ? { ...restored, path, scope, regression: false }
      : undefined,
  );
  const [issue, setIssue] = useState("");
  const sequence = useRef(0);
  const active = useRef<{
    path?: string;
    scope: string;
    controller: AbortController;
  } | null>(null);
  const current =
    path && snapshot?.path === path && snapshot.scope === scope
      ? snapshot
      : undefined;
  // 外部切走又切回同一个版本时不能让已失效的快照复现。
  if (snapshot && !current) setSnapshot(undefined);
  const reset = () => {
    sequence.current++;
    active.current?.controller.abort();
    active.current = null;
    setSnapshot(undefined);
    setIssue("");
    onPassed?.(false);
  };
  // 外部改比较方式或切换修订也要作废旧请求。保存新稿时路径需等服务端返回。
  useLayoutEffect(() => {
    const task = active.current;
    if (
      task &&
      (task.scope !== scope || (task.path !== undefined && task.path !== path))
    ) {
      sequence.current++;
      task.controller.abort();
      active.current = null;
    }
  }, [path, scope]);
  useLayoutEffect(
    () => () => {
      sequence.current++;
      active.current?.controller.abort();
    },
    [],
  );
  const execute = (
    mode: Trial["mode"],
    overrides?: {
      month?: string;
      end_month?: string;
      comparison?: NonNullable<Trial["comparison"]>;
      regression?: boolean;
    },
  ) =>
    run(async () => {
      reset();
      const id = sequence.current;
      const regression = !!overrides?.regression;
      const form = liveTrial(
        overrides?.month ?? period,
        overrides?.end_month ?? end,
        overrides?.comparison ?? comparison,
        regression ? [] : codes,
      );
      const query: Trial =
        mode === "live" ? form : { ...form, mode, companies: [], perspective };
      const task = {
        scope: scopeFor(form),
        path: path || undefined,
        controller: new AbortController(),
      };
      active.current = task;
      try {
        // 首次保存不创建预期，只有作者确认过的回归用例才会随草稿提交。
        const saved =
          !published && saveForTrial ? await saveForTrial() : record;
        if (sequence.current !== id || (!published && !saved)) return;
        const actual = saved
          ? (`${root}/drafts/${encodeURIComponent(saved.id)}/${saved.revision}` as const)
          : path;
        if (!actual) return;
        task.path = actual;
        const reply = await api<Result>(
          published
            ? `${root}/published/${published.agent_id}/${published.id}/execute`
            : `${root}/drafts/${encodeURIComponent(saved!.id)}/${saved!.revision}/test`,
          !published && mode === "live"
            ? {
                ...query,
                ...(baselines.length ? { baselines } : {}),
                ...(regression ? { regression: true } : {}),
              }
            : query,
          task.controller.signal,
        );
        if (sequence.current !== id) return;
        if (
          !matchesTrial(query, reply, published?.revision ?? saved?.revision)
        ) {
          setIssue(
            "返回的范围或版本与本次请求不一致。请重新核对权限与版本后再试。",
          );
          return;
        }
        setSnapshot({
          path: actual,
          scope: task.scope,
          trial: query,
          result: reply,
          regression,
        });
        onPassed?.(
          mode === "live" &&
            !reply.unverified_assets?.length &&
            cases.length > 0 &&
            reply.checks?.length === cases.length &&
            cases.every((item) =>
              reply.checks?.some((c) => c.month === item.month && c.passed),
            ),
        );
      } catch (error) {
        if (sequence.current === id) setIssue(issueText(error));
      }
    });

  const exportReport = (kind: string) =>
    run(async () => {
      if (
        !current ||
        !path ||
        !current.result.export_allowed ||
        !current.result.proof
      )
        return;
      const task = { path, scope, controller: new AbortController() };
      active.current?.controller.abort();
      active.current = task;
      setIssue("");
      try {
        await download(
          path,
          current.trial,
          current.result.proof,
          kind,
          task.controller.signal,
        );
      } catch {
        if (!task.controller.signal.aborted)
          setIssue("导出未完成，请核对授权并按原条件重新执行。");
      }
    });
  return { path, current, issue, reset, execute, exportReport };
}
