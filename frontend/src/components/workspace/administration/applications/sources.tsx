"use client";

import { Globe, Database, Cable } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  kinds,
  sourcePath,
  type Knowledge,
  type Source,
  type SourceKind,
  type EditorProps,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { KnowledgeEditor } from "./knowledge-editor";
import { SourceEditor } from "./source-editor";

const icons = { web: Globe, api: Cable, database: Database };
export function Sources(props: EditorProps) {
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
  if (editor)
    return (
      <SourceEditor {...props} {...editor} close={() => open(undefined)} />
    );
  if (knowledge)
    return (
      <KnowledgeEditor
        {...props}
        {...knowledge}
        close={() => show(undefined)}
      />
    );
  return (
    <div className="space-y-6">
      <p className="text-muted-foreground text-sm">
        数据库只学习结构，不采集样本。新字段需确认后发布，学到的外键仅作为候选。网页和接口按问题关键词实时读取。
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
                        : kind !== "database"
                          ? "按需读取"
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
                  {kind === "database" && (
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
                          字段与关联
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
