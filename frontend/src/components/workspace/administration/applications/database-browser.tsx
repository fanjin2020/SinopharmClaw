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
import {
  sourcePath,
  type EditorProps,
  type Knowledge,
  type Source,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import {
  DatabaseObjectList,
  TABLE_LIMIT,
  type DatabaseObject,
} from "./database-object-list";
import { describeImpact, type Impact } from "./impact";

interface Directory {
  impact?: Impact;
  revision: number;
  schemas: string[];
  db_schema: string | null;
  saved_schema: string | null;
  objects: DatabaseObject[];
  selected: string[];
  missing: string[];
}

export function DatabaseBrowser({
  app,
  refresh,
  source,
  prepare,
  close,
}: EditorProps & {
  source: Source;
  prepare?: (draft: Knowledge) => void;
  close: () => void;
}) {
  const path = sourcePath(app.id, source.id);
  // 本次弹窗只操作打开时的来源版本，避免列表刷新后把旧勾选提交给新配置。
  const [openedRevision] = useState(source.revision);
  const [schema, setSchema] = useState<string>();
  const [schemas, setSchemas] = useState<string[]>([]);
  const [directory, setDirectory] = useState<Directory>();
  // 一个来源最终只保存一个模式。临时勾选按模式隔离，同名的表不会串选。
  const [changes, setChanges] = useState(new Map<string | null, string[]>());
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [retry, setRetry] = useState(0);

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
        if (openedRevision !== result.revision) {
          setError("连接配置已变更，请关闭目录并刷新来源列表后重新选表。");
          return;
        }
        setSchemas(result.schemas);
        setDirectory(result);
      })
      .catch((e) => {
        if (!controller.signal.aborted)
          setError(e instanceof Error ? e.message : "目录加载失败");
      });
    return () => controller.abort();
  }, [path, schema, retry, openedRevision]);

  const mode = directory?.db_schema ?? null;
  const pending = changes.get(mode);
  const original = directory?.selected ?? [];
  // 切回某个模式时表可能已被移除，只允许提交此刻仍在目录中的对象。
  const available = new Set(directory?.objects.map((x) => x.name));
  const selected = pending?.filter((name) => available.has(name)) ?? original;
  const current = new Set(selected);
  const added = selected.filter((name) => !original.includes(name)).length;
  const removed =
    original.filter((name) => !current.has(name)).length +
    (directory?.missing.length ?? 0);
  const switched = !!directory && mode !== directory.saved_schema;
  const dirty = added > 0 || removed > 0 || switched;
  const otherChanges = changes.size > (pending ? 1 : 0);
  const canSave =
    directory &&
    dirty &&
    selected.length > 0 &&
    selected.length <= TABLE_LIMIT &&
    !saving;

  function update(names: string[]) {
    const chosen = new Set(names);
    const next = new Map(changes);
    if (
      original.length === chosen.size &&
      original.every((name) => chosen.has(name))
    )
      next.delete(mode);
    else next.set(mode, names);
    setChanges(next);
    setError("");
  }

  function dismiss() {
    if (saving) return;
    if (!changes.size || window.confirm("有未保存的选表修改，确认放弃并关闭？"))
      close();
  }

  async function save(learn = false) {
    if (!directory || !canSave) return;
    const warnings = [];
    if ((switched || removed > 0) && (source.has_draft || source.published))
      warnings.push(
        "切换模式或移除已选对象会清空本来源的草稿、发布版本和关联角色授权，需要重新学习和审核。",
      );
    if (warnings.length && directory.impact)
      warnings.push(describeImpact(directory.impact));
    if (otherChanges)
      warnings.push("只保存当前模式，其他模式的临时勾选将放弃。");
    if (
      warnings.length &&
      !window.confirm(warnings.join("\n") + "\n确认保存选择？")
    )
      return;
    setSaving(true);
    setError("");
    let revision: number;
    try {
      const result = await directoryApi<{ revision: number }>(
        path + "/selection",
        "PUT",
        {
          ...(directory.impact && (switched || removed > 0)
            ? { impact_stamp: directory.impact.stamp }
            : {}),
          revision: directory.revision,
          db_schema: mode,
          tables: selected,
        },
      );
      revision = result?.revision ?? directory.revision + 1;
    } catch (e) {
      setError(e instanceof Error ? e.message : "选表保存失败");
      setSaving(false);
      return;
    }
    // 明确区分已保存和已学习。第二步失败后仅重试学习，不重放选表或清除已审核内容。
    if (learn && prepare) {
      const method =
        source.has_draft && !switched && !removed ? "incremental" : "full";
      try {
        const next = await directoryApi<Knowledge>(
          path + "/learn?mode=" + method + "&revision=" + revision,
          "POST",
        );
        await refresh().catch(() =>
          toast.error("字典已生成，列表刷新失败，请稍后刷新。"),
        );
        close();
        prepare(next);
      } catch (e) {
        await refresh().catch(() => undefined);
        close();
        toast.error(
          "选表已保存，请仅重试学习。" +
            (e instanceof Error ? e.message : "请检查来源状态。"),
        );
      }
      return;
    }
    // 已写入的选择不重复提交，刷新列表失败时单独告知用户。
    try {
      await refresh();
      toast.success(
        source.has_draft && !switched && !removed
          ? "已保存选择，请执行增量学习并审核新增字段"
          : "已保存选择，请执行全量学习后审核字段",
      );
    } catch {
      toast.error("选择已保存，来源列表刷新失败，请刷新页面。");
    }
    close();
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) dismiss();
      }}
    >
      <DialogContent
        className="flex max-h-[92dvh] flex-col gap-3 overflow-y-auto p-4 sm:max-w-2xl sm:p-6"
        showCloseButton={!saving}
      >
        <DialogHeader className="pr-6 text-left">
          <DialogTitle>浏览并选表</DialogTitle>
          <DialogDescription className="break-all">
            {app.name} / {source.name} ·
            勾选表或视图后保存。仅浏览不会改变配置。
          </DialogDescription>
        </DialogHeader>
        {schemas.length > 0 && (
          <label className="flex items-center gap-2 text-sm">
            模式
            <select
              aria-label="模式"
              className="bg-background max-w-48 min-w-0 rounded-md border px-2 py-1.5"
              value={directory?.db_schema ?? schema ?? ""}
              disabled={saving || schemas.length === 1}
              onChange={(event) => {
                setDirectory(undefined);
                setError("");
                setSchema(event.target.value);
              }}
            >
              {schemas.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
            {schemas.length > 1 && (
              <span className="text-muted-foreground text-xs">
                每条连接只保存一个模式
              </span>
            )}
          </label>
        )}
        {!directory && !error && <p role="status">正在读取数据库目录…</p>}
        {directory && (
          <>
            {switched && (
              <p className="text-sm break-all text-amber-700 dark:text-amber-400">
                保存将替换原模式「{directory.saved_schema}」的选择。
              </p>
            )}
            {!!directory.missing.length && (
              <p className="max-h-20 overflow-y-auto text-sm break-all text-amber-700 dark:text-amber-400">
                原配置在此模式中不可见，保存后将移除「
                {directory.missing.join("、")}」。请核对表名和权限。
              </p>
            )}
            <DatabaseObjectList
              objects={directory.objects}
              selected={selected}
              disabled={saving}
              update={update}
            />
          </>
        )}
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2 border-t pt-3">
          {directory && (
            <div
              className="mr-auto text-xs max-sm:flex max-sm:w-full max-sm:items-center max-sm:justify-between"
              aria-live="polite"
            >
              <p className="font-medium tabular-nums">
                已选 {selected.length} / {TABLE_LIMIT}
              </p>
              <p className="text-muted-foreground">
                {!selected.length
                  ? "请至少选一项"
                  : switched
                    ? "将替换原模式"
                    : dirty
                      ? "新增 " + added + " · 移除 " + removed
                      : "与原选择一致"}
              </p>
            </div>
          )}
          {directory && pending && (
            <Button
              size="sm"
              variant="ghost"
              disabled={saving}
              onClick={() => update(original)}
            >
              {switched ? "重置本模式" : "恢复原选择"}
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            disabled={saving}
            onClick={dismiss}
          >
            关闭
          </Button>
          {!directory && error && (
            <Button
              size="sm"
              onClick={() => {
                setError("");
                setRetry(retry + 1);
              }}
            >
              重新加载
            </Button>
          )}
          {directory && (
            <Button
              variant="outline"
              size="sm"
              disabled={!canSave}
              onClick={() => void save()}
            >
              {saving ? "保存中…" : "保存选择"}
            </Button>
          )}
          {directory && prepare && (
            <Button
              size="sm"
              disabled={!canSave}
              onClick={() => void save(true)}
            >
              保存并准备字典
            </Button>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
