"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { SourcePath } from "@/core/api/business-routes";
import {
  knowledgePayload,
  type GlossaryWarning,
  type Knowledge,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { BreakdownPreview } from "./breakdown-preview";
import { GlossaryWarnings } from "./glossary-reference";
import { PublishedMetricPreview } from "./published-metric-preview";

interface Inspection {
  checks: {
    name: string;
    depends: string[];
    path: string[];
    status: string;
    value: string | null;
  }[];
  removed: string[];
  glossary_warnings?: GlossaryWarning[];
}

export function RuleCheck({
  draft,
  update,
  path,
  published,
}: {
  draft: Knowledge;
  update: (d: Knowledge) => void;
  path: SourcePath;
  published: boolean;
}) {
  const [samples, fill] = useState<Record<string, string>>({});
  const [checked, show] = useState<Inspection>();
  const [question, ask] = useState("");
  const [answer, respond] = useState("");
  const [error, fail] = useState("");
  const [busy, setBusy] = useState(false);
  async function run(trial: boolean) {
    setBusy(true);
    fail("");
    respond("");
    show(undefined);
    try {
      if (trial) {
        const result = await directoryApi<{ answer: string }>(
          `${path}/trial`,
          "POST",
          { revision: draft.revision, question },
        );
        respond(result.answer);
      } else {
        show(
          await directoryApi<Inspection>(`${path}/inspect`, "POST", {
            ...knowledgePayload(draft),
            samples: Object.fromEntries(
              Object.entries(samples).filter(([, v]) => v.trim()),
            ),
          }),
        );
      }
    } catch (e) {
      fail(e instanceof Error ? e.message : "核验失败");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="space-y-4 text-sm">
      <div className="space-y-3 rounded-xl border p-4">
        <h3 className="font-semibold">草稿校验与依赖关系</h3>
        <p className="text-muted-foreground">
          给基础指标填写模拟值即可试算。这里不会访问业务明细。不填数值也能检查关联路径与公式依赖。
        </p>
        <div className="grid gap-3 md:grid-cols-3">
          {draft.metrics
            ?.filter((m) => !m.formula)
            .map((m) => (
              <label key={m.name}>
                {m.name} {m.unit}
                <Input
                  value={Object.hasOwn(samples, m.name) ? samples[m.name] : ""}
                  placeholder="模拟数值"
                  inputMode="decimal"
                  onChange={(e) => {
                    fill({ ...samples, [m.name]: e.target.value });
                    show(undefined);
                  }}
                />
              </label>
            ))}
        </div>
        <Button disabled={busy} size="sm" onClick={() => void run(false)}>
          校验并试算草稿
        </Button>
        <GlossaryWarnings warnings={checked?.glossary_warnings} />
        {checked && (
          <div className="divide-y rounded-lg border px-3">
            {checked.checks.map((c) => (
              <div
                key={c.name}
                className="flex flex-wrap items-center justify-between gap-2 py-3"
              >
                <div>
                  <strong>{c.name}</strong> · {c.status}
                  <p className="text-muted-foreground mt-1 text-xs break-all">
                    {c.depends.length
                      ? "依赖 " + c.depends.join("、")
                      : "公司过滤路径 " + c.path.join(" → ")}
                  </p>
                </div>
                <span className="font-mono">{c.value ?? "不可计算"}</span>
              </div>
            ))}
            {checked.removed.length > 0 && (
              <p className="text-destructive py-2">
                待移除 · {checked.removed.join("、")}
              </p>
            )}
            {!checked.checks.length && (
              <p className="py-2">已校验当前字典，尚未添加指标。</p>
            )}
          </div>
        )}
      </div>
      <div className="space-y-3 rounded-xl border p-4">
        <h3 className="font-semibold">已发布指标试问</h3>
        <p className="text-muted-foreground">
          只按当前账号的应用、业务角色和部门范围查询已发布版本。草稿和试算值均不参与。
        </p>
        <div className="flex gap-2">
          <Input
            placeholder="例如，2026年第一季度按公司统计毛利率同比"
            value={question}
            maxLength={300}
            onChange={(e) => {
              ask(e.target.value);
              respond("");
            }}
          />
          <Button
            size="sm"
            variant="outline"
            disabled={!published || !question.trim() || busy}
            onClick={() => void run(true)}
          >
            查询已发布版本
          </Button>
        </div>
        {answer && (
          <pre className="bg-muted max-h-80 overflow-auto rounded-lg p-3 text-xs whitespace-pre-wrap">
            {answer}
          </pre>
        )}
      </div>
      {published && <PublishedMetricPreview key={path} path={path} />}
      {published && <BreakdownPreview key={path + "/breakdowns"} path={path} />}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      <div className="space-y-2 rounded-xl border p-4">
        <h3 className="font-semibold">最近十个指标版本</h3>
        <p className="text-muted-foreground">
          历史口径可放回当前草稿。字段、关联与权限沿用现有配置，重新审核后才能生效。
        </p>
        {draft.editions?.map((v) => (
          <details key={v.version} className="border-t py-2">
            <summary className="cursor-pointer">
              版本 {v.version} · {new Date(v.at).toLocaleString("zh-CN")} ·{" "}
              {v.metrics.length} 个指标
            </summary>
            {v.metrics.map((m) => (
              <p className="my-2 break-all" key={m.name}>
                {m.name} ·{" "}
                {m.formula?.trim()
                  ? m.formula
                  : [
                      m.table,
                      m.field,
                      m.operation,
                      m.time_key,
                      m.time_mode,
                      m.filters
                        ?.map((c) => c.field + c.op + c.value)
                        .join(" 且 "),
                    ]
                      .filter(Boolean)
                      .join(" · ")}{" "}
                {m.unit}
              </p>
            ))}
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => {
                if (window.confirm("用此版本替换草稿中的指标清单？")) {
                  show(undefined);
                  fill({});
                  update({ ...draft, metrics: v.metrics });
                }
              }}
            >
              恢复到草稿
            </Button>
          </details>
        ))}
      </div>
    </section>
  );
}
