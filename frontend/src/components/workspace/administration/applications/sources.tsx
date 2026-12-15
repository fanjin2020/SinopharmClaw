"use client";

import { Globe, Database, Cable } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/core/i18n/hooks";
import {
  kinds,
  sourcePath,
  type Knowledge,
  type Source,
  type SourceKind,
  type EditorProps,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { IntelligenceDesk } from "./intelligence-desk";
import { KnowledgeEditor } from "./knowledge-editor";
import { SourceEditor } from "./source-editor";

const icons = { web: Globe, api: Cable, database: Database };
type SourceTab = "sources" | "joint" | "quality" | "knowledge" | "metrics";

export function Sources({
  tab = "sources",
  ...props
}: EditorProps & { tab?: SourceTab }) {
  const { app, refresh } = props;
  const [editor, open] = useState<{ kind: SourceKind; source?: Source }>();
  const [knowledge, show] = useState<{ source: Source; initial: Knowledge }>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  async function action(
    source: Source,
    kind: "verify" | "learn" | "knowledge" | "remove",
  ) {
    if (
      kind === "remove" &&
      !window.confirm(
        "移除“" +
          source.name +
          "”及该来源的字段字典？不会删除业务数据库中的数据。",
      )
    )
      return;
    setBusy(source.id);
    setError("");
    const path = sourcePath(app.id, source.id) + "/" + kind;
    try {
      if (kind === "learn" || kind === "knowledge") {
        const initial = await directoryApi<Knowledge>(
          path,
          kind === "learn" ? "POST" : "GET",
        );
        if (kind === "learn") await refresh();
        show({ source, initial });
      } else if (kind === "verify") {
        const result = await directoryApi<{ message: string }>(path, "POST");
        toast.success(result.message);
      } else {
        await directoryApi(path, "POST", { revision: source.revision });
        await refresh();
        toast.success("来源已移除");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy("");
    }
  }
  if (knowledge)
    return (
      <KnowledgeEditor
        {...props}
        {...knowledge}
        startOnMetrics={tab === "metrics"}
        close={() => show(undefined)}
      />
    );
  if (tab === "joint" || tab === "quality") {
    return <IntelligenceDesk aid={app.id} tab={tab} />;
  }
  if (tab === "knowledge" || tab === "metrics") {
    return (
      <DictionaryList
        sources={app.sources}
        busy={!!busy}
        error={error}
        open={(source) => void action(source, "knowledge")}
      />
    );
  }
  return (
    <div className="space-y-6">
      {editor && (
        <SourceEditor {...props} {...editor} close={() => open(undefined)} />
      )}
      <p className="text-muted-foreground text-sm">
        数据库学习表结构，API
        根据响应生成字段草稿。审核指标并发布后，请到角色管理核对字段授权。网页仅保留资料配置。
      </p>
      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      {(["database", "web", "api"] as const).map((kind) => {
        const Icon = icons[kind];
        const sources = app.sources.filter((x) => x.kind === kind);
        return (
          <section className="rounded-xl border" key={kind}>
            <div className="bg-muted/40 flex items-center justify-between rounded-t-xl p-3">
              <h3 className="flex items-center gap-2 text-sm font-semibold">
                <Icon size={16} />
                {kinds[kind]} · {sources.length}
              </h3>
              <Button
                size="sm"
                variant="outline"
                disabled={!!busy}
                onClick={() => open({ kind })}
              >
                新增{kinds[kind]}
              </Button>
            </div>
            {sources.length === 0 && (
              <p className="text-muted-foreground p-4 text-sm">
                尚未添加{kinds[kind]}
              </p>
            )}
            {sources.map((src) => (
              <div
                key={src.id}
                className="flex flex-wrap items-center justify-between gap-2 border-t p-3 text-sm"
              >
                <div>
                  <strong>{src.name}</strong>
                  <p className="text-muted-foreground mt-1 text-xs">
                    {busy === src.id
                      ? "处理中…"
                      : !src.enabled
                        ? "已停用"
                        : kind === "web"
                          ? "资料配置"
                          : src.published
                            ? "字典已发布"
                            : src.has_draft
                              ? "待审核"
                              : src.connection === "system-hr"
                                ? "系统人力库"
                                : "待学习"}{" "}
                    · {src.keywords?.join("、") || "无附加关键词"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  <Button
                    disabled={!!busy}
                    size="sm"
                    variant="ghost"
                    onClick={() => void action(src, "verify")}
                  >
                    验证连接
                  </Button>
                  {kind !== "web" && (
                    <>
                      <Button
                        disabled={!!busy}
                        size="sm"
                        variant="outline"
                        onClick={() => void action(src, "learn")}
                      >
                        {src.has_draft ? "增量学习" : "学习结构"}
                      </Button>
                      {src.has_draft && (
                        <Button
                          disabled={!!busy}
                          size="sm"
                          onClick={() => void action(src, "knowledge")}
                        >
                          字段与关联 · 指标中心
                        </Button>
                      )}
                    </>
                  )}
                  <Button
                    disabled={!!busy}
                    size="sm"
                    variant="ghost"
                    onClick={() => open({ kind, source: src })}
                  >
                    编辑
                  </Button>
                  <Button
                    disabled={!!busy}
                    size="sm"
                    variant="ghost"
                    className="text-destructive"
                    onClick={() => void action(src, "remove")}
                  >
                    移除
                  </Button>
                </div>
              </div>
            ))}
          </section>
        );
      })}
    </div>
  );
}

// 字段与指标属于具体来源。只列当前应用已有字典的来源，选定后再读取内容。
function DictionaryList({
  sources,
  busy,
  error,
  open,
}: {
  sources: Source[];
  busy: boolean;
  error: string;
  open: (source: Source) => void;
}) {
  const { t } = useI18n();
  const nav = t.administration.navigation;
  const available = sources.filter(
    (source) => source.kind !== "web" && source.has_draft,
  );
  if (!available.length)
    return (
      <p role="status" className="text-muted-foreground text-sm">
        {nav.noSource}
      </p>
    );
  return (
    <>
      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      <ul className="divide-y rounded-lg border">
        {available.map((source) => (
          <li
            key={source.id}
            className="flex flex-wrap items-center justify-between gap-2 p-3"
          >
            <span className="text-sm">
              {source.name} · {kinds[source.kind]}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => open(source)}
            >
              {nav.openSource}
              <span className="sr-only">{source.name}</span>
            </Button>
          </li>
        ))}
      </ul>
    </>
  );
}
