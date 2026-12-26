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

type View = {
  aid: string;
  tab: "joint" | "quality";
};

export function IntelligenceDesk(props: View) {
  // 切换应用或标签时丢弃上一个视图的草稿，防止把旧目录提交到新应用。
  return <DeskView key={props.aid + "/" + props.tab} {...props} />;
}

function DeskView({ aid, tab }: View) {
  const [state, setState] = useState<{ catalog: Catalog; data?: Quality }>();
  const [error, fail] = useState("");
  const [busy, pending] = useState(false);
  const base = `applications/${encodeURIComponent(aid)}/` as const;
  const fetchDesk = useCallback(
    async (signal?: AbortSignal) => {
      const [catalog, data] = await Promise.all([
        directoryApi<Catalog>(`${base}joint`, "GET", undefined, signal),
        tab === "quality"
          ? directoryApi<Quality>(`${base}quality`, "GET", undefined, signal)
          : undefined,
      ]);
      return { catalog, data };
    },
    [base, tab],
  );
  useEffect(() => {
    const stop = new AbortController();
    void fetchDesk(stop.signal)
      .then((next) => {
        if (!stop.signal.aborted) setState(next);
      })
      .catch((e: unknown) => {
        if (!stop.signal.aborted)
          fail(e instanceof Error ? e.message : "加载失败");
      });
    return () => stop.abort();
  }, [fetchDesk]);

  const run: DeskProps["run"] = async (...[path, method, body]) => {
    if (busy) return false;
    pending(true);
    fail("");
    try {
      if (path) {
        if (method === "PUT")
          await directoryApi(`${base}${path}`, method, body);
        else await directoryApi(`${base}${path}`, method, body);
      }
      try {
        setState(await fetchDesk());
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
          <JointEditor
            base={base}
            catalog={state.catalog}
            run={run}
            busy={busy}
          />
        )
      ) : (
        !error && <p role="status">正在读取应用配置…</p>
      )}
    </div>
  );
}
