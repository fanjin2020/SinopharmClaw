"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { sourcePath } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

type Scope = {
  appId: string;
  sourceId: string;
  table: string;
  revision: number;
  disabled?: boolean;
};

export function MappingReview(props: Scope) {
  return (
    <MappingCheck
      key={JSON.stringify([
        props.appId,
        props.sourceId,
        props.table,
        props.revision,
      ])}
      {...props}
    />
  );
}

function MappingCheck({ appId, sourceId, table, revision, disabled }: Scope) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [failed, setFailed] = useState(false);
  async function check() {
    setBusy(true);
    setNotice("");
    setFailed(false);
    try {
      const result = await directoryApi<{ state: string; message: string }>(
        `${sourcePath(appId, sourceId)}/mapping-check`,
        "POST",
        { table, revision, company_code: code.trim() },
      );
      setNotice(result.message);
      setFailed(result.state === "invalid");
    } catch (cause) {
      setNotice(
        cause instanceof Error ? cause.message : "暂时无法检查组织映射。",
      );
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="space-y-2 rounded-lg border p-3 text-sm">
      <summary className="cursor-pointer font-medium">
        公司／部门映射自检
      </summary>
      <p className="text-muted-foreground text-xs">
        检查已保存的路径。留空只校验结构。填写本人获授权的公司编码，可按发布路径限量验证匹配，只显示诊断状态。
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          aria-label="映射自检公司编码"
          className="max-w-52"
          maxLength={128}
          value={code}
          disabled={Boolean(disabled) || busy}
          placeholder="公司编码（可选）"
          onChange={(event) => {
            setCode(event.target.value);
            setNotice("");
          }}
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={Boolean(disabled) || busy || !table}
          onClick={() => void check()}
        >
          {busy ? "检查中…" : code.trim() ? "检查映射和匹配" : "检查组织路径"}
        </Button>
      </div>
      {notice && !disabled && (
        <p role={failed ? "alert" : "status"}>{notice}</p>
      )}
    </details>
  );
}
