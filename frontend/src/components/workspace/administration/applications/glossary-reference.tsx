"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  BusinessField,
  GlossaryRef,
  GlossaryWarning,
  Knowledge,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";
import {
  decision,
  displayName,
  editFields,
} from "@/core/organization/knowledge-review";

import {
  EnterpriseGlossary,
  GlossaryRulesForm,
  type EnterpriseTerm,
} from "./enterprise-glossary";

type Candidate = GlossaryRef & {
  domain: string;
  name: string;
  evidence: string[];
  model_allowed: boolean;
};
type ColdStart = {
  status: string;
  candidates: Candidate[];
  profile_hints: string[];
  truncated?: boolean;
};
type Alignment = {
  candidates: {
    app_id: string;
    source_id: string;
    source_name: string;
    table: string;
    column: string;
    label: string;
    evidence: string;
    reference?: GlossaryRef | null;
    warnings: {
      label: string;
      code: string;
      actual?: string;
      expected?: string;
    }[];
  }[];
  truncated?: boolean;
};

export function GlossaryWarnings({
  warnings,
}: {
  warnings?: GlossaryWarning[];
}) {
  if (!warnings?.length) return null;
  return (
    <ul className="space-y-1 rounded-md border p-2 text-xs">
      {warnings.map((item) => (
        <li
          key={[item.kind, item.table, item.name, item.code, item.label].join(
            "/",
          )}
        >
          {[item.table, item.name].filter(Boolean).join(".")} · V
          {item.reference.version} · {item.label}
          {item.current_version != null && " · 当前 V" + item.current_version}
          {item.expected && " · 术语要求 " + item.expected}
          {item.actual && " · 草稿填写 " + item.actual}
          {item.code === "unit_display" && " · 同量纲展示单位"}
          {item.code === "unverified" && " · 待核对"}
        </li>
      ))}
    </ul>
  );
}

export function GlossaryReference({
  draft,
  table,
  update,
  disabled,
  appId,
  sourceId,
}: {
  draft: Knowledge;
  table: string;
  update: (next: Knowledge) => void;
  disabled: boolean;
  appId: string;
  sourceId: string;
}) {
  const [column, select] = useState("");
  const [domain, setDomain] = useState("");
  const [profiles, setProfiles] = useState(false);
  type Lookup<T> = { draft: Knowledge; column: string; value: T };
  const [coldResult, setCold] = useState<Lookup<ColdStart>>();
  const [alignResult, setAlign] = useState<Lookup<Alignment>>();
  const [modelResult, setExplanation] = useState<Lookup<string>>();
  const resultValue = <T,>(result?: Lookup<T>) =>
    !disabled && result?.draft === draft && result.column === column
      ? result.value
      : undefined;
  const cold = resultValue(coldResult);
  const align = resultValue(alignResult);
  const explanation = resultValue(modelResult);
  const [busy, setBusy] = useState(false);
  const current = useRef<{ draft: Knowledge; column: string }>(null);
  useEffect(() => {
    current.current = disabled ? null : { draft, column };
    return () => {
      current.current = null;
    };
  }, [draft, column, disabled]);
  const fields = Object.entries(draft.tables[table]?.fields ?? {}).filter(
    ([key]) => decision(draft, table, key) !== "ignored",
  );
  const from = fields.find(([key]) => key === column);
  const path =
    "enterprise-glossary/sources/" +
    encodeURIComponent(appId) +
    "/" +
    encodeURIComponent(sourceId);
  function apply(term: EnterpriseTerm, reference: GlossaryRef, copy: boolean) {
    // 等待版本确认期间，草稿或字段可能已经切换。
    if (
      !from ||
      current.current?.draft !== draft ||
      current.current.column !== column
    ) {
      toast.error("字段或草稿已变动，请重新选择并引用。");
      return false;
    }
    const [key, field] = from;
    if (
      !window.confirm(
        "将术语「" +
          term.name +
          "」V" +
          reference.version +
          " 引用到字段「" +
          key +
          "」的草稿？",
      )
    )
      return false;
    const values: Partial<BusinessField> = {
      glossary_ref: reference,
      ...(copy
        ? {
            label: term.name,
            definition: term.definition || field.definition,
            unit: term.unit || field.unit,
            aliases: term.aliases || field.aliases,
          }
        : {}),
    };
    update(editFields(draft, table, [{ key, values, mark: "manual" }]));
    return true;
  }
  async function applyReference(reference: GlossaryRef) {
    try {
      const term = await directoryApi<EnterpriseTerm>(
        "enterprise-glossary/" +
          reference.term_id +
          "/versions/" +
          reference.version,
      );
      apply(term, reference, false);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "术语版本已变化。");
    }
  }
  async function request(action: "suggest" | "alignment") {
    setBusy(true);
    try {
      const body = {
        revision: draft.revision,
        table,
        column,
        domain,
        include_profile_hints: profiles,
      };
      if (action === "suggest") {
        const result = await directoryApi<ColdStart>(
          path + "/suggest",
          "POST",
          body,
        );
        if (
          current.current?.draft === draft &&
          current.current.column === column
        )
          setCold({ draft, column, value: result });
      } else {
        const result = await directoryApi<Alignment>(
          path + "/alignment",
          "POST",
          body,
        );
        if (
          current.current?.draft === draft &&
          current.current.column === column
        )
          setAlign({ draft, column, value: result });
      }
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "无法读取术语建议。",
      );
    } finally {
      setBusy(false);
    }
  }
  async function explain(candidate: Candidate) {
    if (
      !window.confirm(
        "发送候选术语的审核释义" +
          (profiles ? "和可用画像分类" : "") +
          "给配置的模型？",
      )
    )
      return;
    setBusy(true);
    setExplanation(undefined);
    try {
      const result = await directoryApi<{ explanation: string }>(
        path + "/explain",
        "POST",
        {
          revision: draft.revision,
          table,
          column,
          domain,
          include_profile_hints: profiles,
          candidate: { term_id: candidate.term_id, version: candidate.version },
        },
      );
      if (current.current?.draft === draft && current.current.column === column)
        setExplanation({ draft, column, value: result.explanation || "模型未返回释义，保留人工审核。" });
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "模型释义暂不可用。",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-3">
      <label className="block max-w-md space-y-1 text-sm">
        <span>字段</span>
        <select
          className="bg-background block w-full rounded-md border p-2"
          value={from ? column : ""}
          onChange={(event) => select(event.target.value)}
          disabled={disabled}
        >
          <option value="">选择本表的业务字段</option>
          {fields.map(([key, field]) => (
            <option key={key} value={key}>
              {displayName(key, field.label)}
            </option>
          ))}
        </select>
      </label>
      {from && (
        <>
          {from[1].glossary_ref && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              已引用术语 V{from[1].glossary_ref.version}
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={disabled}
                onClick={() =>
                  update(
                    editFields(draft, table, [
                      {
                        key: column,
                        values: { glossary_ref: null },
                        mark: "manual",
                      },
                    ]),
                  )
                }
              >
                移除引用
              </Button>
            </div>
          )}
          <GlossaryWarnings
            warnings={draft.glossary_warnings?.filter(
              (warning) =>
                warning.kind === "field" &&
                warning.table === table &&
                warning.name === column &&
                warning.reference.version === from[1].glossary_ref?.version &&
                warning.reference.term_id === from[1].glossary_ref?.term_id,
            )}
          />
          <GlossaryRulesForm
            rules={from[1].glossary_rules}
            update={(rules) => {
              if (!disabled)
                update(
                  editFields(draft, table, [
                    {
                      key: column,
                      values: { glossary_rules: rules },
                      mark: "manual",
                    },
                  ]),
                );
            }}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Input
              className="max-w-40"
              aria-label="限定业务领域"
              placeholder="限定业务领域"
              value={domain}
              disabled={busy || disabled}
              onChange={(event) => {
                setDomain(event.target.value);
                setCold(undefined);
                setAlign(undefined);
                setExplanation(undefined);
              }}
            />
            <label className="text-sm">
              <input
                type="checkbox"
                checked={profiles}
                disabled={busy || disabled}
                onChange={(event) => {
                  setProfiles(event.target.checked);
                  setCold(undefined);
                  setExplanation(undefined);
                }}
              />{" "}
              加入可用画像分类
            </label>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy || disabled}
              onClick={() => void request("suggest")}
            >
              本地术语候选
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy || disabled}
              onClick={() => void request("alignment")}
            >
              跨应用字段对齐建议
            </Button>
          </div>
          {cold && (
            <div
              className="space-y-2 rounded-md border p-2 text-sm"
              role="status"
            >
              {cold.status === "restricted" && (
                <p>此字段受限，保留人工审核。</p>
              )}
              {cold.status === "no_match" && <p>无匹配术语，保留人工审核。</p>}
              {cold.status === "ambiguous" && <p>存在多项匹配，请逐项核对。</p>}
              {cold.truncated && (
                <p>候选检索已达上限，可按业务领域缩小范围。</p>
              )}
              {cold.profile_hints.map((hint) => (
                <p key={hint}>{hint}</p>
              ))}
              {cold.candidates.map((candidate) => (
                <div
                  key={candidate.term_id}
                  className="flex flex-wrap items-center gap-2"
                >
                  <span>
                    {candidate.domain} / {candidate.name} V{candidate.version} ·
                    匹配 {candidate.evidence.join("、")}
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={disabled || busy}
                    onClick={() =>
                      void applyReference({
                        term_id: candidate.term_id,
                        version: candidate.version,
                      })
                    }
                  >
                    引用至草稿
                  </Button>
                  {candidate.model_allowed && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={busy || disabled}
                      onClick={() => void explain(candidate)}
                    >
                      请求模型释义
                    </Button>
                  )}
                </div>
              ))}
              {explanation && <p>模型释义建议 · {explanation}</p>}
            </div>
          )}
          {align && (
            <div
              className="space-y-2 rounded-md border p-2 text-sm"
              role="status"
            >
              <p>对齐建议需审核编码、映射、粒度、有效期、日历和使用权限。</p>
              {!align.candidates.length && (
                <p>当前可见的已发布字段中暂无候选。</p>
              )}
              {align.truncated && <p>结果已达展示上限。</p>}
              {align.candidates.map((item) => (
                <div
                  key={[
                    item.app_id,
                    item.source_id,
                    item.table,
                    item.column,
                  ].join("/")}
                >
                  <p>
                    {item.source_name} / {item.table}.{item.column} ·{" "}
                    {item.label} · {item.evidence}
                  </p>
                  {item.warnings.map((warning) => (
                    <p
                      key={warning.label}
                      className="text-muted-foreground text-xs"
                    >
                      {warning.label} ·{" "}
                      {warning.code === "conflict"
                        ? "冲突"
                        : warning.code === "unit_display"
                          ? "同量纲展示单位"
                          : "待核"}
                      {warning.expected && " · 本字段 " + warning.expected}
                      {warning.actual && " · 候选字段 " + warning.actual}
                    </p>
                  ))}
                  {item.reference &&
                    !item.warnings.some(
                      (warning) =>
                        warning.code === "stale" || warning.code === "conflict",
                    ) && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={disabled || busy}
                        onClick={() => {
                          if (item.reference)
                            void applyReference(item.reference);
                        }}
                      >
                        仅引用候选术语 V{item.reference.version}
                      </Button>
                    )}
                </div>
              ))}
            </div>
          )}
        </>
      )}
      <EnterpriseGlossary
        defaultOpen
        disabled={disabled}
        fieldLabel={from ? displayName(from[0], from[1].label) : undefined}
        onApply={(term, reference) => apply(term, reference, true)}
      />
    </div>
  );
}
