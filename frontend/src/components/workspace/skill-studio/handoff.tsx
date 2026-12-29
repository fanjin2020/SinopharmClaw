import { useState } from "react";

import { Button } from "@/components/ui/button";

import {
  api,
  type Context,
  type Published,
  type Result,
  type Trial,
} from "./api";
import { TrialPanel } from "./trial";

export type Preview = {
  app: string;
  agent: string;
  skill: string;
  revision: number;
  current_revision: number;
  changed: boolean;
  trial: Trial;
  companies: string[];
};

export type Transfer = Preview & { token: string };

export function HandoffPanel({
  transfer,
  context,
  published,
  onTrialChange,
}: {
  transfer: Transfer;
  context: Context;
  published: Published;
  onTrialChange?: (trial: Trial) => void;
}) {
  const [result, setResult] = useState<Result>();
  const { trial, companies, revision, token } = transfer;
  const changed =
    transfer.changed ||
    transfer.current_revision !== revision ||
    published.revision !== revision;
  if (result && !changed) {
    return (
      <TrialPanel
        context={context}
        published={published}
        steps={published.charts ?? []}
        restored={{ trial, result }}
        onTrialChange={onTrialChange}
      />
    );
  }

  // 确认前不挂载可编辑表单，避免凭据失效时退回当前月及全部授权公司。
  return (
    <section className="space-y-3 rounded-lg border p-4 text-sm">
      <h3 className="font-semibold">核对聊天中的查询条件</h3>
      <p>
        统计期间　{trial.month}
        {trial.end_month ? " 至 " + trial.end_month : ""}
      </p>
      <p>比较方式　{trial.comparison?.length ? trial.comparison : "不比较"}</p>
      <p className="max-h-32 overflow-y-auto break-all">
        公司编码（{companies.length} 家）　{companies.join("、")}
      </p>
      <p>
        原技能版本 V{revision} · 当前版本 V{published.revision}
      </p>
      {changed ? (
        <p role="alert">技能发布版本已变化，已停止执行。请返回聊天重新查询。</p>
      ) : (
        <>
          <p>确认后将按当前权限重新取数。链接限本人使用一次，2 分钟内有效。</p>
          <Button
            disabled={context.busy}
            onClick={() =>
              void context.run(async () => {
                setResult(await api<Result>("/handoff/execute", { token }));
              })
            }
          >
            确认原条件并执行
          </Button>
        </>
      )}
    </section>
  );
}
