"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import type { SourcePath } from "@/core/api/business-routes";
import {
  type Knowledge,
  type knowledgePayload,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { describeImpact, type Impact } from "./impact";

type Payload = ReturnType<typeof knowledgePayload>;
type CaseList = { enabled: boolean; cases: { id: string; question: string }[] };
type Shadow = {
  id?: string;
  status: "equal" | "changed" | "missing" | "incomparable" | "denied";
  direction?: "up" | "down";
  reason?: string;
  metric?: string;
  old_unit?: string;
  new_unit?: string;
  unit_normalized?: boolean;
  companies?: number;
  period?: string;
  snapshot_at?: string;
  expires_at?: string;
};
type BatchShadowItem = Shadow & { case_id: string; question: string };
type BatchShadow = {
  enabled: boolean;
  summary: {
    total: number;
    equal: number;
    changed: number;
    missing: number;
    incomparable: number;
    denied: number;
  };
  items: BatchShadowItem[];
};

const shadowStatus = {
  equal: "一致",
  changed: "变动",
  missing: "缺数或不可披露",
  incomparable: "不可比",
  denied: "无权复核",
} satisfies Record<Shadow["status"], string>;

export function ShadowRegression({
  path,
  payload,
  disabled,
  onAccept,
}: {
  path: SourcePath;
  payload: Payload;
  disabled: boolean;
  onAccept: (id: string, payload: Payload) => void;
}) {
  const [cases, setCases] = useState<CaseList>();
  const [selected, select] = useState("");
  const [report, setReport] = useState<{ result: Shadow; payload: Payload }>();
  const [batchReport, setBatchReport] = useState<{
    result: BatchShadow;
    payload: Payload;
  }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void directoryApi<CaseList>(
      `${path}/shadow-cases`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((value) => {
        if (!controller.signal.aborted) setCases(value);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(String(err));
      });
    return () => controller.abort();
  }, [path]);
  const current =
    report && JSON.stringify(report.payload) === JSON.stringify(payload)
      ? report.result
      : undefined;
  const currentBatch =
    batchReport &&
    JSON.stringify(batchReport.payload) === JSON.stringify(payload)
      ? batchReport.result
      : undefined;

  async function compare() {
    setError("");
    setReport(undefined);
    setBusy(true);
    try {
      const result = await directoryApi<Shadow>(
        `${path}/shadow-regression`,
        "POST",
        { knowledge: payload, case_id: selected },
      );
      setReport({ result, payload });
    } catch (err) {
      setError(err instanceof Error ? err.message : "回归执行失败");
    } finally {
      setBusy(false);
    }
  }

  async function compareAll() {
    setError("");
    setBatchReport(undefined);
    setBusy(true);
    try {
      const result = await directoryApi<BatchShadow>(
        `${path}/shadow-regression/batch`,
        "POST",
        { knowledge: payload },
      );
      setBatchReport({ result, payload });
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量回归执行失败");
    } finally {
      setBusy(false);
    }
  }

  function acceptResult(item: Shadow) {
    if (
      !item.id ||
      !item.expires_at ||
      Date.now() >= Date.parse(item.expires_at)
    ) {
      setError("影子回归已过期，请重新执行。");
      return;
    }
    onAccept(item.id, payload);
  }

  return (
    <section
      className="space-y-2 rounded-lg border p-3 text-sm"
      aria-label="发布前影子回归"
    >
      <h3 className="font-medium">发布前影子回归</h3>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {cases?.enabled === false && (
        <p className="text-muted-foreground">
          此来源尚未开启发布前影子回归，可在上方「来源治理开关与查询配额」中直接启用。
        </p>
      )}
      {cases?.enabled && !cases.cases.length && (
        <p className="text-muted-foreground">
          请先在质量看板添加本人可复核的标准问答用例。
        </p>
      )}
      {!!cases?.cases.length && (
        <div className="flex flex-wrap items-end gap-2">
          <label className="min-w-0 flex-1 space-y-1">
            <span>标准问答用例</span>
            <select
              className="bg-background block w-full rounded-md border p-2"
              value={selected}
              disabled={busy}
              onChange={(e) => {
                select(e.target.value);
                setReport(undefined);
              }}
            >
              <option value="">选择用例</option>
              {cases.cases.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.question}
                </option>
              ))}
            </select>
          </label>
          <Button
            size="sm"
            variant="outline"
            disabled={disabled || busy || !selected}
            onClick={() => void compare()}
          >
            运行影子回归
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={disabled || busy}
            onClick={() => void compareAll()}
          >
            批量回归全部用例（{cases.cases.length}）
          </Button>
        </div>
      )}
      {(report && !current) || (batchReport && !currentBatch) ? (
        <p role="status">草稿已更改，请重新运行回归。</p>
      ) : null}
      {current && (
        <div className="space-y-1" role="status">
          <p>
            {shadowStatus[current.status]}
            {current.direction === "up"
              ? " · 上升"
              : current.direction === "down"
                ? " · 下降"
                : ""}
            {current.metric ? " · " + current.metric : ""}
            {current.unit_normalized && current.old_unit && current.new_unit
              ? ` · 单位已归一化（${current.old_unit} → ${current.new_unit}）`
              : ""}
          </p>
          {current.reason && <p>{current.reason}</p>}
          {current.snapshot_at && (
            <p className="text-muted-foreground">
              采集于 {new Date(current.snapshot_at).toLocaleString()} ·{" "}
              {current.period} · {current.companies} 家公司
            </p>
          )}
          {current.id &&
            (current.status === "equal" || current.status === "changed") && (
              <Button
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => acceptResult(current)}
              >
                关联至本次发布
              </Button>
            )}
        </div>
      )}
      {currentBatch && (
        <div className="space-y-2 rounded-md border p-2" role="status">
          <p className="text-xs font-medium">
            批量回归汇总：共 {currentBatch.summary.total} 条 · 一致{" "}
            {currentBatch.summary.equal} · 变动 {currentBatch.summary.changed} ·
            缺数 {currentBatch.summary.missing} · 不可比{" "}
            {currentBatch.summary.incomparable} · 无权{" "}
            {currentBatch.summary.denied}
          </p>
          <ul className="max-h-56 space-y-1 overflow-y-auto text-xs">
            {currentBatch.items.map((item) => (
              <li
                key={item.case_id}
                className="flex flex-wrap items-center justify-between gap-2 border-t pt-1"
              >
                <span className="min-w-0 flex-1 break-words">
                  {item.question} · <strong>{shadowStatus[item.status]}</strong>
                  {item.direction === "up"
                    ? "（上升）"
                    : item.direction === "down"
                      ? "（下降）"
                      : ""}
                  {item.unit_normalized && item.old_unit && item.new_unit
                    ? ` · 单位已归一化（${item.old_unit} → ${item.new_unit}）`
                    : ""}
                  {item.reason ? " · " + item.reason : ""}
                </span>
                {item.id &&
                  (item.status === "equal" || item.status === "changed") && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={disabled}
                      onClick={() => acceptResult(item)}
                    >
                      关联此结果
                    </Button>
                  )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

type Mapping = { table: string; previous: string; replacement: string };
type Candidate = Mapping & {
  previous_type: string;
  replacement_type: string;
  profile_similarity?: number;
  reason?: string;
};
type Remaps = {
  revision: number;
  generation?: string;
  candidates: Candidate[];
  requires_key_review: string[];
};
type Preview = {
  metrics: string[];
  affected: string[];
  validation?: string;
  authorization: Impact;
  role_review: (Mapping & { roles: { role: string; purposes: string[] }[] })[];
  draft?: Knowledge;
};

export function StructureRemap({
  path,
  revision,
  disabled,
  onApplied,
  onBusy,
}: {
  path: SourcePath;
  revision: number;
  disabled: boolean;
  onApplied: (draft: Knowledge) => void;
  onBusy: (busy: boolean) => void;
}) {
  const [choices, setChoices] = useState<Remaps>();
  const [mapping, setMapping] = useState<Candidate[]>([]);
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(action: "list" | "preview" | "apply") {
    setBusy(true);
    onBusy(true);
    setError("");
    try {
      if (action === "list") {
        setChoices(
          await directoryApi<Remaps>(`${path}/remap?revision=${revision}`),
        );
        setMapping([]);
        setPreview(undefined);
      } else {
        const payload = {
          revision,
          mappings: mapping.map(({ table, previous, replacement }) => ({
            table,
            previous,
            replacement,
          })),
          ...(action === "apply" && preview
            ? { impact_stamp: preview.authorization.stamp }
            : {}),
        };
        const result = await directoryApi<Preview>(
          `${path}/remap/${action}`,
          "POST",
          payload,
        );
        if (result.draft) onApplied(result.draft);
        else setPreview(result);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "重映射处理失败");
    } finally {
      setBusy(false);
      onBusy(false);
    }
  }

  return (
    <section
      className="space-y-2 rounded-lg border p-3 text-sm"
      aria-label="结构变更重映射"
    >
      <h3 className="font-medium">结构变更重映射</h3>
      <Button
        size="sm"
        variant="outline"
        disabled={disabled || busy}
        onClick={() => void submit("list")}
      >
        查看扫描到的替换候选
      </Button>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {choices && (
        <>
          {choices.generation && (
            <p className="text-muted-foreground">
              来源代次 {choices.generation.slice(0, 12)} · 版本{" "}
              {choices.revision}
            </p>
          )}
          {!!choices.requires_key_review.length && (
            <p>
              组织键、唯一键或关联结构待审核 ·{" "}
              {choices.requires_key_review.join("、")}
            </p>
          )}
          {!choices.candidates.length && (
            <p className="text-muted-foreground">
              本次扫描没有可对照的旧列和新列。
            </p>
          )}
          {!!choices.candidates.length && (
            <fieldset
              className="max-h-64 space-y-2 overflow-y-auto"
              disabled={disabled || busy}
            >
              <legend>选择已核对业务含义的旧列和新列</legend>
              {choices.candidates.map((item) => {
                const checked = mapping.includes(item);
                const conflicting = mapping.some(
                  (other) =>
                    other.table === item.table &&
                    (other.previous === item.previous ||
                      other.replacement === item.replacement),
                );
                return (
                  <label
                    className="flex items-start gap-2 text-sm break-all"
                    key={JSON.stringify([
                      item.table,
                      item.previous,
                      item.replacement,
                    ])}
                  >
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={checked}
                      disabled={
                        !!item.reason ||
                        (conflicting && !checked) ||
                        (!checked && mapping.length >= 50)
                      }
                      onChange={() => {
                        setMapping(
                          checked
                            ? mapping.filter((other) => other !== item)
                            : [...mapping, item],
                        );
                        setPreview(undefined);
                      }}
                    />
                    <span>
                      {item.table} · {item.previous}（{item.previous_type}）→{" "}
                      {item.replacement}（{item.replacement_type}）
                      {item.profile_similarity === undefined
                        ? ""
                        : ` · 画像相似度 ${Math.round(item.profile_similarity * 100)}%`}
                      {item.reason ? " · " + item.reason : ""}
                    </span>
                  </label>
                );
              })}
            </fieldset>
          )}
          {!!choices.candidates.length && (
            <Button
              size="sm"
              variant="outline"
              disabled={disabled || busy || !mapping.length}
              onClick={() => void submit("preview")}
            >
              预览草稿补丁
            </Button>
          )}
        </>
      )}
      {preview && (
        <div className="space-y-2 rounded-md border p-2">
          <p>
            指标引用 {preview.metrics.join("、") || "无"} · 受影响指标{" "}
            {preview.affected.join("、") || "无"}
          </p>
          <p className="whitespace-pre-line">
            {describeImpact(preview.authorization)}
          </p>
          {preview.role_review.some((item) => item.roles.length > 0) && (
            <div>
              <p>旧列授权待复核</p>
              <ul className="list-disc pl-5">
                {preview.role_review.flatMap((item) =>
                  item.roles.map(({ role, purposes }, index) => (
                    <li
                      key={JSON.stringify([item.table, item.previous, index])}
                    >
                      {item.table}.{item.previous} · {role} ·{" "}
                      {purposes
                        .map(
                          (action) =>
                            ({
                              aggregate: "汇总",
                              group: "分组",
                              export: "导出",
                              detail: "明细",
                            })[action] ?? action,
                        )
                        .join("、")}
                    </li>
                  )),
                )}
              </ul>
            </div>
          )}
          <p>保存后请审核并启用新列。字段用途由角色管理员另行授权。</p>
          {preview.validation && (
            <p className="text-muted-foreground">{preview.validation}</p>
          )}
          <Button
            size="sm"
            variant="outline"
            disabled={disabled || busy}
            onClick={() => void submit("apply")}
          >
            确认保存重映射草稿
          </Button>
        </div>
      )}
    </section>
  );
}
