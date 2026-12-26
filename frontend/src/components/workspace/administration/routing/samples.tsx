"use client";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import {
  label,
  selectStyle,
  intentLabels,
  type Intent,
  type Props,
  type Sample,
} from "./types";

interface Input {
  event_id?: string;
  agent_id: string;
  skill: string;
  question: string;
}
const empty = {
  id: "",
  question: "",
  agent_id: "",
  skill: "",
  approved: false,
  validation: false,
  revision: 0,
};
export function SampleManager({
  state,
  busy,
  save,
  initial,
}: Props & { initial: Input }) {
  const [draft, set] = useState<Sample>({ ...empty, ...initial });
  const [query, search] = useState("");
  const [page, go] = useState(0);
  const lines = draft.question
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  const invalid =
    !lines.length ||
    lines.length > (draft.id || draft.event_id ? 1 : 1000) ||
    lines.some((s) => s.length < 2 || s.length > 300);
  const [reviewFilter, filter] = useState("all");
  const kind = draft.intent ?? "route";
  const control = kind !== "route" && kind !== "correction";
  const agent = state.agents.find((a) => a.id === draft.agent_id);
  const match = state.samples.filter(
    (s) =>
      (reviewFilter === "all" ||
        (reviewFilter === "pending"
          ? !s.approved
          : reviewFilter === "approved"
            ? s.approved
            : reviewFilter === (s.intent ?? "route"))) &&
      (s.question + label(state, s.agent_id, s.skill)).includes(query.trim()),
  );
  const start =
    Math.min(page, Math.max(0, Math.ceil(match.length / 20) - 1)) * 20;
  const visible = match.slice(start, start + 20);
  const pending = visible
    .filter((s) => !s.approved)
    .map(({ id, revision }) => ({ id, revision }));
  async function submit() {
    const { id, agent_id, skill, validation, revision } = draft;
    if (invalid || (!control && !agent)) return;
    const intent = kind === "route" ? {} : { intent: kind };
    if (!id && lines.length > 1) {
      const rows = lines.map((question) => ({
        question,
        ...intent,
        agent_id,
        skill,
        validation,
      }));
      if (await save("samples/import", { rows }, "POST")) set(empty);
      return;
    }
    const payload = {
      question: lines[0],
      agent_id,
      skill,
      validation,
      revision,
      ...intent,
    };
    if (
      id
        ? await save(`samples/${id}`, payload, "PUT")
        : await save(
            draft.event_id
              ? `corrections/${encodeURIComponent(draft.event_id)}`
              : "samples",
            payload,
            "POST",
          )
    )
      set(empty);
  }
  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">业务问法标注</h2>
        <Button
          disabled={busy}
          variant="outline"
          onClick={() => void save("generate")}
        >
          自动生成待审样本
        </Button>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <fieldset
          disabled={busy}
          className="grid gap-3 rounded-xl border p-4 md:grid-cols-2"
        >
          <label className="md:col-span-2">
            样本问法
            <textarea
              className="bg-background mt-2 block w-full resize-y rounded-md border px-3 py-2"
              rows={draft.id ? 2 : 4}
              maxLength={draft.id ? 300 : 301000}
              aria-describedby="dispatch-batch-hint"
              required
              value={draft.question}
              placeholder="只填写脱敏业务问题，请勿输入姓名、账号和真实明细"
              onChange={(e) => set({ ...draft, question: e.target.value })}
            />
          </label>
          <p
            id="dispatch-batch-hint"
            className="text-muted-foreground text-xs md:col-span-2"
          >
            {draft.id
              ? "编辑单条样本。"
              : "同一目标和用途的问法每行一条，单次最多 1000 条。重复项会跳过，冲突时整批退回。"}
            每条 2 至 300 字。只提交脱敏问法。
          </p>
          {draft.event_id && (
            <p className="text-muted-foreground text-xs md:col-span-2">
              正在纠正一条调度记录。请手动填写一条脱敏问法，核对正确意图后送审。
            </p>
          )}
          <label>
            标注意图
            <select
              className={selectStyle}
              value={kind}
              onChange={(e) => {
                const intent = e.target.value as Intent;
                set({
                  ...draft,
                  intent,
                  ...(intent === "route" || intent === "correction"
                    ? {}
                    : { agent_id: "", skill: "" }),
                });
              }}
            >
              {Object.entries(intentLabels).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          {!control && (
            <>
              <label>
                目标智能体
                <select
                  className={selectStyle}
                  value={agent?.id ?? ""}
                  required
                  onChange={(e) =>
                    set({ ...draft, agent_id: e.target.value, skill: "" })
                  }
                >
                  <option value="">请选择</option>
                  {state.agents.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                目标技能
                <select
                  className={selectStyle}
                  value={draft.skill}
                  disabled={!agent}
                  onChange={(e) => set({ ...draft, skill: e.target.value })}
                >
                  <option value="">只选择智能体</option>
                  {Object.keys(agent?.skills ?? {}).map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={draft.validation}
              onChange={(e) => set({ ...draft, validation: e.target.checked })}
            />
            独立验证集，不用于训练
          </label>
          <div className="flex justify-end gap-2">
            {(draft.id || draft.event_id) && (
              <Button
                type="button"
                variant="outline"
                onClick={() => set(empty)}
              >
                取消修改
              </Button>
            )}
            <Button
              disabled={
                (!agent && !control) ||
                invalid ||
                (!!draft.skill &&
                  !Object.keys(agent?.skills ?? {}).includes(draft.skill))
              }
            >
              {lines.length > 1 && !draft.id
                ? "批量送审 " + lines.length + " 条"
                : "保存待审样本"}
            </Button>
          </div>
        </fieldset>
      </form>
      <Input
        aria-label="搜索调度样本"
        value={query}
        placeholder="按问法、智能体或技能筛选"
        onChange={(e) => {
          search(e.target.value);
          go(0);
        }}
      />
      {pending.length > 0 && (
        <div className="flex items-center justify-between gap-2">
          <p className="text-muted-foreground text-xs">
            逐条核对本页中的目标、用途和脱敏情况后再通过。
          </p>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => {
              if (
                window.confirm(
                  "确认已核对本页 " +
                    pending.length +
                    " 条待审问法、目标和用途？",
                )
              )
                void save("samples/approve", { rows: pending });
            }}
          >
            通过本页 {pending.length} 条
          </Button>
        </div>
      )}
      <select
        aria-label="筛选样本"
        className={selectStyle + " max-w-xs"}
        value={reviewFilter}
        onChange={(e) => {
          filter(e.target.value);
          go(0);
        }}
      >
        <option value="all">全部样本</option>
        <option value="pending">待审核</option>
        <option value="approved">已审核</option>
        {Object.entries(intentLabels).map(([k, v]) => (
          <option value={k} key={k}>
            {v}
          </option>
        ))}
      </select>
      <div className="divide-y">
        {visible.map((s) => (
          <article
            className="flex flex-wrap items-center justify-between gap-3 py-3"
            key={s.id}
          >
            <div className="min-w-0 flex-1 basis-52">
              <p className="font-medium break-all">{s.question}</p>
              <p className="text-muted-foreground text-xs">
                {intentLabels[s.intent ?? "route"]}{" "}
                {s.agent_id && label(state, s.agent_id, s.skill)} ·{" "}
                {s.validation ? "验证" : "训练"} ·{" "}
                {s.approved ? "已审核" : "待审核"}
              </p>
            </div>
            <div className="flex gap-1">
              {!s.approved && (
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    void save(`samples/${s.id}/approve`, {
                      revision: s.revision,
                    })
                  }
                >
                  审核通过
                </Button>
              )}
              <Button
                size="sm"
                variant="outline"
                onClick={() => set(s)}
                disabled={busy}
              >
                编辑
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => {
                  if (
                    window.confirm(
                      "确认删除样本？已发布的模型要重新训练并切换版本后才会变化。",
                    )
                  )
                    void save(`samples/${s.id}/remove`, {
                      revision: s.revision,
                    });
                }}
              >
                删除
              </Button>
            </div>
          </article>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <span>共 {match.length} 条</span>
        <Button
          size="sm"
          variant="outline"
          disabled={!start}
          onClick={() => go(start / 20 - 1)}
        >
          上一页
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={start + 20 >= match.length}
          onClick={() => go(start / 20 + 1)}
        >
          下一页
        </Button>
      </div>
    </section>
  );
}
