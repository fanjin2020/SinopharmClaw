"use client";

import { useEffect, useState, useCallback } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { directoryApi } from "@/core/organization/directory";

import {
  type Catalog,
  type Quality,
  type DeskProps,
} from "./intelligence-types";
import { JointEditor } from "./joint-editor";
import { QualityPanel } from "./quality-panel";

export function IntelligenceDesk({
  aid,
  tab,
}: {
  aid: string;
  tab: "joint" | "quality";
}) {
  const [state, setState] = useState<{ catalog: Catalog; data?: Quality }>();
  const [error, fail] = useState("");
  const [busy, pending] = useState(false);
  const base = "applications/" + aid + "/";
  const reload = useCallback(
    async (signal?: AbortSignal) => {
      const [catalog, data] = await Promise.all([
        directoryApi<Catalog>(base + "joint", "GET", undefined, signal),
        tab === "quality"
          ? directoryApi<Quality>(base + "quality", "GET", undefined, signal)
          : undefined,
      ]);
      if (!signal?.aborted) setState({ catalog, data });
    },
    [base, tab],
  );
  useEffect(() => {
    const stop = new AbortController();
    void reload(stop.signal).catch((e: unknown) => {
      if (!stop.signal.aborted)
        fail(e instanceof Error ? e.message : "加载失败");
    });
    return () => stop.abort();
  }, [reload]);

  const run: DeskProps["run"] = async (path, method, body) => {
    if (busy) return false;
    pending(true);
    fail("");
    try {
      if (path) await directoryApi(base + path, method, body);
      try {
        await reload();
      } catch {
        fail("请刷新列表确认最新状态，避免重复提交");
        setState(undefined);
        return false;
      }
      if (path)
        toast.success(
          path.endsWith("/run") ? "复测完成，请查看结果" : "已更新",
        );
      return true;
    } catch (e) {
      fail(e instanceof Error ? e.message : "操作失败");
      return false;
    } finally {
      pending(false);
    }
  };
  return (
    <div className="space-y-4 text-sm">
      {error && (
        <div className="flex items-center gap-2">
          <p className="text-destructive" role="alert">
            {error}
          </p>
          <Button
            disabled={busy}
            variant="outline"
            size="sm"
            onClick={() => void run("", "POST")}
          >
            刷新
          </Button>
        </div>
      )}
      {state ? (
        state.data ? (
          <QualityPanel
            catalog={{
              ...state.catalog,
              sources: state.catalog.sources.filter((s) => s.app_id === aid),
            }}
            data={state.data}
            run={run}
            busy={busy}
          />
        ) : (
          <JointEditor catalog={state.catalog} run={run} busy={busy} />
        )
      ) : (
        !error && <p role="status">正在读取应用配置…</p>
      )}
    </div>
  );
}
