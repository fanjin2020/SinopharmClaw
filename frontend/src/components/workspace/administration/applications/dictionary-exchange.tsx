"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";
import type {
  BusinessField,
  Knowledge,
} from "@/core/organization/applications";
import { decision, editFields } from "@/core/organization/knowledge-review";

type TextFields = Partial<
  Pick<BusinessField, "label" | "definition" | "unit" | "aliases">
>;
type Change = { table: string; key: string; values: TextFields };
const labels = {
  label: "业务名称",
  definition: "业务定义",
  unit: "单位",
  aliases: "别名",
};

export function DictionaryExchange({
  appId,
  sourceId,
  draft,
  update,
  disabled,
}: {
  appId: string;
  sourceId: string;
  draft: Knowledge;
  update: (draft: Knowledge) => void;
  disabled?: boolean;
}) {
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<{
    changes: Change[];
    snapshot: Knowledge;
  }>();
  const path =
    "/api/v1/admin/applications/" +
    encodeURIComponent(appId) +
    "/sources/" +
    encodeURIComponent(sourceId) +
    "/dictionary-workbook";

  async function exchange(importFile?: File) {
    setBusy(true);
    setError("");
    setPreview(undefined);
    try {
      const response = importFile
        ? await gatewayFetchRelative(path + "/preview", {
            method: "POST",
            headers: {
              "Content-Type":
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            },
            body: importFile,
          })
        : await gatewayFetchRelative(path);
      if (!response.ok)
        await throwGatewayApiError(response, "字段字典交换失败");
      if (importFile) {
        const result = (await response.json()) as {
          revision: number;
          changes: Change[];
        };
        if (result.revision !== draft.revision)
          throw new Error("当前草稿版本已变，请刷新后重试");
        setPreview({ changes: result.changes, snapshot: draft });
      } else {
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = "字段字典.xlsx";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "字段字典交换失败");
    } finally {
      setBusy(false);
    }
  }

  function apply() {
    if (preview?.snapshot !== draft) return;
    const layers = new Map<string, Change[]>();
    for (const change of preview.changes) {
      const list = layers.get(change.table) ?? [];
      list.push(change);
      layers.set(change.table, list);
    }
    let next = draft;
    for (const [table, changes] of layers) {
      next = editFields(
        next,
        table,
        changes.map(({ key, values }) => ({
          key,
          values,
          ...(decision(draft, table, key) !== "ignored"
            ? { mark: "manual" as const }
            : {}),
        })),
      );
    }
    update(next);
    setPreview(undefined);
  }

  return (
    <details className="space-y-3 rounded-lg border p-3 text-sm">
      <summary className="cursor-pointer font-medium">Excel 字段字典</summary>
      <p className="text-muted-foreground">
        导出已保存的字段字典。工作簿只编辑业务名称、定义、单位和别名。预览确认后可应用到当前草稿，再使用页面的保存与发布流程。
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={Boolean(disabled) || busy}
          onClick={() => void exchange()}
        >
          导出字典
        </Button>
        <Input
          type="file"
          accept=".xlsx"
          className="max-w-sm"
          aria-label="Excel 字段字典"
          disabled={Boolean(disabled) || busy}
          onChange={(event) => {
            setFile(event.target.files?.[0]);
            setPreview(undefined);
            setError("");
          }}
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={
            Boolean(disabled) || busy || !file || file.size > 2 * 1024 * 1024
          }
          onClick={() => void exchange(file)}
        >
          预览导入
        </Button>
      </div>
      {file && file.size > 2 * 1024 * 1024 && (
        <p role="alert">工作簿不能超过 2 MiB。</p>
      )}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {preview && (
        <div className="space-y-2">
          <p role="status">
            {preview.snapshot === draft
              ? "发现 " + preview.changes.length + " 个字段有变化。"
              : "草稿已变更，请重新预览。"}
          </p>
          <ul className="max-h-64 space-y-2 overflow-auto">
            {preview.changes.map(({ table, key, values }) => (
              <li
                key={JSON.stringify([table, key])}
                className="border-b pb-2 break-all"
              >
                <strong>
                  {table} · {key}
                </strong>
                {Object.entries(values).map(([name, value]) => {
                  const before =
                    draft.tables[table]?.fields[key]?.[
                      name as keyof TextFields
                    ];
                  return (
                    <p key={name}>
                      {labels[name as keyof typeof labels]}：
                      {before?.length ? before : "空"} →{" "}
                      {value.length ? value : "空"}
                    </p>
                  );
                })}
              </li>
            ))}
          </ul>
          <Button
            type="button"
            size="sm"
            disabled={
              Boolean(disabled) ||
              busy ||
              !preview.changes.length ||
              preview.snapshot !== draft
            }
            onClick={apply}
          >
            应用到草稿
          </Button>
        </div>
      )}
    </details>
  );
}
