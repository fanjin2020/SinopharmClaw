"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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
  path: string;
  source: Source;
  disabled: boolean;
  onSaved: () => Promise<void>;
}) {
  const isExternalDb =
    source.kind === "database" && source.connection !== "system-hr";
  const isPostgres =
    source.kind === "database" && source.connection === "postgresql";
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
      await directoryApi(path + "/governance", "PUT", {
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
            disabled={disabled || busy || !isPostgres}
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
              {isPostgres
                ? "仅缓存已确认关账月份的授权简单汇总，关账重开或版本变更自动失效"
                : "当前仅外部 PostgreSQL 来源支持"}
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
          <span className="text-xs">单次查询超时毫秒（留空沿用默认 15000）</span>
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
  path: string;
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
