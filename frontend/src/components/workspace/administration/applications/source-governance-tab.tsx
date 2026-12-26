"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { SourcePath } from "@/core/api/business-routes";
import {
  type Knowledge,
  type knowledgePayload,
  type Source,
  type SourceGovernance,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { ClosingPanel } from "./closing-panel";
import { ShadowRegression, StructureRemap } from "./draft-reviews";
import { SourceLineage } from "./source-lineage";

type Payload = ReturnType<typeof knowledgePayload>;

function GovernanceControls({
  path,
  source,
  disabled,
  onSaved,
}: {
  path: SourcePath;
  source: Source;
  disabled: boolean;
  onSaved: () => Promise<void>;
}) {
  const isExternalDb =
    source.kind === "database" && source.connection !== "system-hr";
  const supportsClosingCache =
    source.kind === "database" &&
    ["postgresql", "mysql", "dameng", "vastbase"].includes(source.connection);
  const initial: SourceGovernance = {
    closing_cache_enabled: source.governance?.closing_cache_enabled ?? false,
    shadow_regression_enabled:
      source.governance?.shadow_regression_enabled ?? false,
    query_max_concurrency: source.governance?.query_max_concurrency ?? null,
    query_execution_ms: source.governance?.query_execution_ms ?? null,
  };
  const [form, setForm] = useState<SourceGovernance>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [savedNotice, setSavedNotice] = useState("");

  async function save() {
    setBusy(true);
    setError("");
    setSavedNotice("");
    try {
      await directoryApi(`${path}/governance`, "PUT", {
        revision: source.revision,
        governance: form,
      });
      await onSaved();
      setSavedNotice("治理配置已保存并生效，无需重启服务。");
      toast.success("来源治理配置已更新");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存治理配置失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      className="space-y-3 rounded-lg border p-3 text-sm"
      aria-label="来源治理开关与查询配额"
    >
      <div>
        <h3 className="font-medium">来源治理开关与查询配额</h3>
        <p className="text-muted-foreground text-xs">
          管理员可直接在此启用关账缓存、影子回归或调整单源查询预算，变更自动记录审计日志，不再依赖修改环境变量。
        </p>
      </div>
      {error && (
        <p role="alert" className="text-destructive text-xs">
          {error}
        </p>
      )}
      {savedNotice && (
        <p role="status" className="text-xs text-teal-700 dark:text-teal-300">
          {savedNotice}
        </p>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1"
            checked={form.shadow_regression_enabled}
            disabled={disabled || busy || !isExternalDb}
            onChange={(e) =>
              setForm((prev) => ({
                ...prev,
                shadow_regression_enabled: e.target.checked,
              }))
            }
          />
          <span>
            启用发布前影子回归
            <span className="text-muted-foreground block text-xs">
              {isExternalDb
                ? "允许发布前用本人质量用例对比新旧公式（支持批量与同量纲单位归一化）"
                : "仅外部数据库来源支持"}
            </span>
          </span>
        </label>
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1"
            checked={form.closing_cache_enabled}
            disabled={disabled || busy || !supportsClosingCache}
            onChange={(e) =>
              setForm((prev) => ({
                ...prev,
                closing_cache_enabled: e.target.checked,
              }))
            }
          />
          <span>
            启用已结账汇总缓存
            <span className="text-muted-foreground block text-xs">
              {supportsClosingCache
                ? "缓存已确认关账月份的授权简单汇总（默认 30 分钟，支持 Redis 分布式后端，关账重开或版本变更自动失效）"
                : "当前支持 PostgreSQL、MySQL、达梦、Vastbase 外部数据库来源"}
            </span>
          </span>
        </label>
        <label className="space-y-1">
          <span className="text-xs">单源最大并发数（留空沿用全局默认 3）</span>
          <Input
            type="number"
            min={1}
            max={32}
            placeholder="默认 3（上限受全局预算约束）"
            disabled={disabled || busy}
            value={form.query_max_concurrency ?? ""}
            onChange={(e) =>
              setForm((prev) => ({
                ...prev,
                query_max_concurrency: e.target.value
                  ? Number(e.target.value)
                  : null,
              }))
            }
          />
        </label>
        <label className="space-y-1">
          <span className="text-xs">
            单次查询超时毫秒（留空沿用默认 15000）
          </span>
          <Input
            type="number"
            min={1000}
            max={120000}
            step={1000}
            placeholder="默认 15000 毫秒"
            disabled={disabled || busy}
            value={form.query_execution_ms ?? ""}
            onChange={(e) =>
              setForm((prev) => ({
                ...prev,
                query_execution_ms: e.target.value
                  ? Number(e.target.value)
                  : null,
              }))
            }
          />
        </label>
      </div>
      <div className="flex justify-end">
        <Button
          size="sm"
          variant="outline"
          disabled={disabled || busy}
          onClick={() => void save()}
        >
          保存治理配置
        </Button>
      </div>
    </section>
  );
}

type DriftResult = {
  status: "clean" | "drifted" | "unsupported";
  checked_at: string;
  missing_tables: string[];
  missing_columns: { table: string; column: string }[];
  added_columns: { table: string; column: string }[];
  impacted_metrics?: { name: string; table: string; reasons: string[] }[];
  impacted_skills?: { id: string; title: string; metrics: string[] }[];
};

function SchemaDriftPanel({
  path,
  disabled,
}: {
  path: SourcePath;
  disabled: boolean;
}) {
  const [result, setResult] = useState<DriftResult>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function checkDrift() {
    setBusy(true);
    setError("");
    try {
      setResult(await directoryApi<DriftResult>(`${path}/drift-check`, "POST"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "结构漂移巡检失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      className="space-y-2 rounded-lg border p-3 text-sm"
      aria-label="外库结构漂移巡检"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="font-medium">外库结构漂移巡检</h3>
          <p className="text-muted-foreground text-xs">
            主动只读比对实时外库列结构与已发布字典，不修改现有草稿。
          </p>
        </div>
        <Button
          size="sm"
          variant="outline"
          disabled={disabled || busy}
          onClick={() => void checkDrift()}
        >
          {busy ? "巡检中…" : "立即巡检结构漂移"}
        </Button>
      </div>
      {error && (
        <p role="alert" className="text-destructive text-xs">
          {error}
        </p>
      )}
      {result && (
        <div role="status" className="space-y-1 text-xs">
          {result.status === "clean" && (
            <p className="text-teal-700 dark:text-teal-300">
              结构一致，未检测到表或列漂移（巡检于{" "}
              {new Date(result.checked_at).toLocaleString()}）。
            </p>
          )}
          {result.status === "unsupported" && (
            <p className="text-muted-foreground">
              当前来源未发布或不支持外部库结构漂移巡检。
            </p>
          )}
          {result.status === "drifted" && (
            <div className="space-y-1 text-amber-700 dark:text-amber-300">
              <p className="font-medium">
                检测到结构漂移：缺失表 {result.missing_tables.length} 张 ·
                缺失列 {result.missing_columns.length} 个 · 新增列{" "}
                {result.added_columns.length}{" "}
                个。请使用下方「结构变更重映射」生成替换草稿。
              </p>
              {result.missing_tables.length > 0 && (
                <p>缺失表：{result.missing_tables.join("、")}</p>
              )}
              {result.missing_columns.length > 0 && (
                <p>
                  缺失列：
                  {result.missing_columns
                    .slice(0, 10)
                    .map((c) => `${c.table}.${c.column}`)
                    .join("、")}
                </p>
              )}
              {result.impacted_metrics &&
                result.impacted_metrics.length > 0 && (
                  <p>
                    受影响指标（{result.impacted_metrics.length} 个）：
                    {result.impacted_metrics
                      .slice(0, 8)
                      .map((m) => `${m.name}（${m.reasons.join("；")}）`)
                      .join("、")}
                  </p>
                )}
              {result.impacted_skills && result.impacted_skills.length > 0 && (
                <p>
                  受影响已发布技能（{result.impacted_skills.length} 个）：
                  {result.impacted_skills
                    .slice(0, 8)
                    .map((s) => `${s.title}（涉及：${s.metrics.join("/")}）`)
                    .join("、")}
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

export function SourceGovernanceTab({
  appId,
  source,
  path,
  revision,
  payload,
  dirty,
  metricDirty,
  issue,
  working,
  pending,
  batchActive,
  onAcceptShadow,
  onRemapBusy,
  onRemapApplied,
  refresh,
}: {
  appId: string;
  source: Source;
  path: SourcePath;
  revision: number;
  payload: Payload;
  dirty: boolean;
  metricDirty: boolean;
  issue?: string;
  working: boolean;
  pending: boolean;
  batchActive: boolean;
  onAcceptShadow: (id: string, checked: Payload) => void;
  onRemapBusy: (busy: boolean) => void;
  onRemapApplied: (next: Knowledge) => void;
  refresh: () => Promise<void>;
}) {
  const isExternalDb =
    source.kind === "database" && source.connection !== "system-hr";
  const [shadowRefreshKey, setShadowRefreshKey] = useState(0);

  return (
    <div className="space-y-4">
      <GovernanceControls
        key={source.id + ":" + source.revision}
        path={path}
        source={source}
        disabled={working || dirty || metricDirty}
        onSaved={async () => {
          await refresh();
          setShadowRefreshKey((k) => k + 1);
        }}
      />
      {isExternalDb && source.published && (
        <ShadowRegression
          key={path + ":" + shadowRefreshKey}
          path={path}
          payload={payload}
          disabled={metricDirty || !!issue || working}
          onAccept={onAcceptShadow}
        />
      )}
      {isExternalDb && source.published && (
        <SchemaDriftPanel path={path} disabled={working} />
      )}
      {isExternalDb && (
        <StructureRemap
          key={path + "/" + revision}
          path={path}
          revision={revision}
          disabled={dirty || metricDirty || pending || batchActive}
          onBusy={onRemapBusy}
          onApplied={onRemapApplied}
        />
      )}
      {isExternalDb && (dirty || metricDirty) && (
        <p className="text-muted-foreground text-sm">
          请保存当前草稿后再预览结构重映射。
        </p>
      )}
      {source.published && source.connection !== "system-hr" && (
        <ClosingPanel
          path={path}
          sourceRevision={source.revision}
          kind={source.kind}
        />
      )}
      <SourceLineage appId={appId} sourceId={source.id} />
    </div>
  );
}
