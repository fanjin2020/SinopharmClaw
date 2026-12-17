"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  sourcePath,
  type EditorProps,
  type Source,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

interface Directory {
  revision: number;
  schemas: string[];
  db_schema: string | null;
  saved_schema: string | null;
  objects: { name: string; kind: "table" | "view" }[];
  selected: string[];
  missing: string[];
}

const limit = 128;
export function DatabaseBrowser({
  app,
  refresh,
  source,
  close,
  selecting,
}: EditorProps & { source: Source; close: () => void; selecting: boolean }) {
  const path = sourcePath(app.id, source.id);
  const [editing, setEditing] = useState(selecting);
  const [schema, setSchema] = useState<string>();
  const [directory, setDirectory] = useState<Directory>();
  const [selected, setSelected] = useState<string[]>([]);
  const [term, setTerm] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [retry, setRetry] = useState(0);
  // 换模式或关闭后中断旧请求，防止晚到的目录覆盖当前选择。
  useEffect(() => {
    const controller = new AbortController();
    void directoryApi<Directory>(
      path + "/browse",
      "POST",
      { db_schema: schema },
      controller.signal,
    )
      .then((result) => {
        if (controller.signal.aborted) return;
        setDirectory(result);
        setSelected(result.selected);
      })
      .catch((e) => {
        if (!controller.signal.aborted)
          setError(e instanceof Error ? e.message : "目录加载失败");
      });
    return () => controller.abort();
  }, [path, schema, retry]);
  const objects = directory?.objects ?? [];
  const filtered = objects.filter((x) =>
    x.name.toLowerCase().includes(term.trim().toLowerCase()),
  );
  const current = new Set(selected);
  const allMatches = [
    ...new Set([...selected, ...filtered.map((x) => x.name)]),
  ];
  const switched = directory?.db_schema !== directory?.saved_schema;
  const removing =
    switched ||
    !!directory?.missing.length ||
    !!directory?.selected.some((k) => !current.has(k));
  const changed = removing || directory?.selected.length !== selected.length;
  async function save() {
    if (!directory || saving || !selected.length) return;
    if (
      removing &&
      (source.has_draft || source.published) &&
      !window.confirm(
        "切换模式或移除已选对象会清空本来源的草稿、发布版本和关联角色授权，需要重新学习和审核。确认继续？",
      )
    )
      return;
    setSaving(true);
    setError("");
    try {
      await directoryApi(path + "/selection", "PUT", {
        revision: directory.revision,
        db_schema: directory.db_schema,
        tables: selected,
      });
      await refresh();
      toast.success("业务表已保存，请执行学习后审核字段");
      close();
    } catch (e) {
      setError(e instanceof Error ? e.message : "选表保存失败");
    } finally {
      setSaving(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !saving) close();
      }}
    >
      <DialogContent
        className="max-h-[90dvh] gap-4 overflow-y-auto sm:max-w-2xl"
        showCloseButton={!saving}
      >
        <DialogHeader>
          <DialogTitle>{editing ? "选择业务表" : "浏览数据库"}</DialogTitle>
          <DialogDescription>
            {app.name} / {source.name} ·
            仅查看表和视图名称。每条连接可选一个模式，最多 {limit} 个对象。
          </DialogDescription>
        </DialogHeader>
        {!directory && !error && <p role="status">正在读取数据库目录…</p>}
        {directory && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              {!!directory.schemas.length && (
                <label className="flex items-center gap-2">
                  模式
                  <select
                    className="bg-background max-w-48 rounded-md border px-2 py-1.5"
                    value={directory.db_schema ?? ""}
                    disabled={saving || directory.schemas.length === 1}
                    onChange={(event) => {
                      if (
                        editing &&
                        (directory.selected.length !== selected.length ||
                          directory.selected.some(
                            (name) => !current.has(name),
                          )) &&
                        !window.confirm(
                          "切换模式将放弃当前未保存的勾选，继续？",
                        )
                      )
                        return;
                      setDirectory(undefined);
                      setSelected([]);
                      setTerm("");
                      setError("");
                      setSchema(event.target.value);
                    }}
                  >
                    {directory.schemas.map((key) => (
                      <option key={key}>{key}</option>
                    ))}
                  </select>
                </label>
              )}
              <Input
                className="min-w-36 flex-1"
                aria-label="搜索表或视图"
                placeholder="搜索表或视图"
                value={term}
                onChange={(e) => setTerm(e.target.value)}
              />
            </div>
            {switched && (
              <p className="text-sm text-amber-700 dark:text-amber-400">
                当前显示其他模式，保存后将替换原模式的选择。
              </p>
            )}
            {!!directory.missing.length && (
              <p className="text-sm break-all text-amber-700 dark:text-amber-400">
                原配置在此模式中不可见，保存后将移除「
                {directory.missing.join("、")}」。请核对表名和权限。
              </p>
            )}
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span>
                显示 {filtered.length} / {objects.length} · 已选{" "}
                {selected.length}
              </span>
              {editing && (
                <div className="flex gap-1">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={
                      saving || !filtered.length || allMatches.length > limit
                    }
                    onClick={() => setSelected(allMatches)}
                  >
                    全选筛选结果
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={saving || !selected.length}
                    onClick={() => setSelected([])}
                  >
                    清空选择
                  </Button>
                </div>
              )}
            </div>
            <div className="max-h-[40dvh] divide-y overflow-y-auto rounded-lg border text-sm">
              {!filtered.length && (
                <p className="text-muted-foreground p-5 text-center">
                  {objects.length
                    ? "未找到匹配的表或视图"
                    : "此模式没有可见的业务表或视图"}
                </p>
              )}
              {filtered.map(({ name, kind }) => (
                <label
                  key={kind + name}
                  className="hover:bg-muted/60 flex items-center gap-3 px-3 py-2.5"
                >
                  {editing && (
                    <input
                      type="checkbox"
                      aria-label={name}
                      checked={current.has(name)}
                      disabled={
                        saving ||
                        (!current.has(name) && selected.length >= limit)
                      }
                      onChange={(e) =>
                        setSelected(
                          e.target.checked
                            ? [...selected, name]
                            : selected.filter((x) => x !== name),
                        )
                      }
                    />
                  )}
                  <span className="flex-1 break-all">{name}</span>
                  {!editing && current.has(name) && (
                    <span className="text-xs text-emerald-700 dark:text-emerald-400">
                      已选
                    </span>
                  )}
                  <span className="bg-muted text-muted-foreground rounded px-2 py-1 text-xs">
                    {kind === "table" ? "表" : "视图"}
                  </span>
                </label>
              ))}
            </div>
          </>
        )}
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={saving} onClick={close}>
            关闭
          </Button>
          {!directory && error && (
            <Button
              onClick={() => {
                setError("");
                setRetry(retry + 1);
              }}
            >
              重新加载
            </Button>
          )}
          {directory &&
            (editing ? (
              <Button
                disabled={saving || !selected.length || !changed}
                onClick={() => void save()}
              >
                {saving ? "保存中…" : "保存选择"}
              </Button>
            ) : (
              <Button onClick={() => setEditing(true)}>选择业务表</Button>
            ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
