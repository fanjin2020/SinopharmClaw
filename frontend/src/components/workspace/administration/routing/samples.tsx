"use client";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import { label, selectStyle, type Props, type Sample } from "./types";

interface Input {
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
  const agent = state.agents.find((a) => a.id === draft.agent_id);
  const match = state.samples.filter((s) =>
    (s.question + label(state, s.agent_id, s.skill)).includes(query.trim()),
  );
  const start =
    Math.min(page, Math.max(0, Math.ceil(match.length / 20) - 1)) * 20;
  async function submit() {
    const { id, question, agent_id, skill, validation, revision } = draft;
    if (
      await save(
        id ? "samples/" + id : "samples",
        { question, agent_id, skill, validation, revision },
        id ? "PUT" : "POST",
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
            <Input
              maxLength={300}
              required
              value={draft.question}
              placeholder="只填写脱敏业务问题，请勿输入姓名、账号和真实明细"
              onChange={(e) => set({ ...draft, question: e.target.value })}
            />
          </label>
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
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={draft.validation}
              onChange={(e) => set({ ...draft, validation: e.target.checked })}
            />
            独立验证集，不用于训练
          </label>
          <div className="flex justify-end gap-2">
            {draft.id && (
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
                !agent ||
                !draft.question.trim() ||
                (!!draft.skill &&
                  !Object.keys(agent?.skills ?? {}).includes(draft.skill))
              }
            >
              保存待审样本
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
      <div className="divide-y">
        {match.slice(start, start + 20).map((s) => (
          <article
            className="flex flex-wrap items-center justify-between gap-3 py-3"
            key={s.id}
          >
            <div className="min-w-0 flex-1 basis-52">
              <p className="font-medium break-all">{s.question}</p>
              <p className="text-muted-foreground text-xs">
                {label(state, s.agent_id, s.skill)} ·{" "}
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
                    void save("samples/" + s.id + "/approve", {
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
                    void save("samples/" + s.id + "/remove", {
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
