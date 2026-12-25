"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { directoryApi } from "@/core/organization/directory";

import {
  label,
  percent,
  statusNames,
  versionName,
  type State,
  type Trial,
} from "./types";

export function BatchPreview({
  state,
  correct,
}: {
  state: State;
  correct: (id: string, skill: string, question: string) => void;
}) {
  const [lines, setLines] = useState("");
  const [compareModel, setCompareModel] = useState("");
  const [running, setRunning] = useState(false);
  const [rows, setRows] = useState<
    { question: string; base: Trial; candidate?: Trial }[]
  >([]);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [error, setError] = useState("");

  function loadSampleQuestions() {
    const generated: string[] = [];
    for (const agent of state.agents) {
      const skillNames = Object.keys(agent.skills);
      if (skillNames.length) {
        generated.push(`用${agent.name}查一下上月${skillNames[0]}`);
      } else {
        generated.push(`让${agent.name}帮我分析本月情况`);
      }
      if (generated.length >= 10) break;
    }
    if (generated.length) setLines(generated.join("\n"));
  }

  async function runBatch() {
    const questions = lines
      .split(/\r?\n/)
      .map((q) => q.trim())
      .filter(Boolean)
      .slice(0, 20);
    if (!questions.length) return;
    setRunning(true);
    setError("");
    setRows([]);
    try {
      const results: { question: string; base: Trial; candidate?: Trial }[] =
        [];
      for (const question of questions) {
        const base = await directoryApi<Trial>("dispatch/preview", "POST", {
          question,
        });
        const candidate = compareModel
          ? await directoryApi<Trial>("dispatch/preview", "POST", {
              question,
              model_id: compareModel,
            })
          : undefined;
        results.push({ question, base, candidate });
      }
      setRows(results);
    } catch (e) {
      setError(e instanceof Error ? e.message : "批量测试失败");
    } finally {
      setRunning(false);
    }
  }

  const diffCount = rows.filter(
    (r) =>
      r.candidate &&
      (r.base.agent !== r.candidate.agent ||
        r.base.skill !== r.candidate.skill ||
        r.base.state !== r.candidate.state),
  ).length;
  const clarifyCount = rows.filter((r) => r.base.state === "clarify").length;

  return (
    <details className="rounded-xl border p-4">
      <summary className="cursor-pointer font-medium">
        批量回归测试与新旧模型 A/B 对比（最多 20 句）
      </summary>
      <div className="mt-3 space-y-3">
        <div className="grid gap-2 md:grid-cols-[minmax(0,1fr)_14rem]">
          <textarea
            aria-label="批量测试问法"
            rows={4}
            className="bg-background rounded-md border px-3 py-2 text-sm"
            placeholder="每行输入一条业务问法，例如：&#10;查看上月各公司人工成本&#10;对比今年上半年营收同比"
            disabled={running}
            value={lines}
            onChange={(e) => setLines(e.target.value)}
          />
          <div className="space-y-2">
            <select
              aria-label="A/B 对比模型"
              className="bg-background h-9 w-full rounded-md border px-2"
              value={compareModel}
              disabled={running}
              onChange={(e) => setCompareModel(e.target.value)}
            >
              <option value="">仅测当前模型（不做对比）</option>
              <option value="builtin">对比内置模型</option>
              {state.versions.map((v) => (
                <option value={v.id} key={v.id}>
                  对比 {versionName(v.id)}
                </option>
              ))}
            </select>
            <Button
              type="button"
              size="sm"
              className="w-full"
              disabled={running || !lines.trim()}
              onClick={() => void runBatch()}
            >
              {running ? "批量匹配中…" : "运行批量对比"}
            </Button>
            {state.agents.length > 0 && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="w-full"
                disabled={running}
                onClick={loadSampleQuestions}
              >
                载入当前能力演练题
              </Button>
            )}
          </div>
        </div>
        {error && (
          <p role="alert" className="text-destructive text-xs">
            {error}
          </p>
        )}
        {rows.length > 0 && (
          <div className="space-y-2" role="status">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <p className="font-medium">
                共测试 {rows.length} 句 · 需澄清 {clarifyCount} 句
                {compareModel ? ` · 模型差异 ${diffCount} 句` : ""}
              </p>
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={onlyIssues}
                  onChange={(e) => setOnlyIssues(e.target.checked)}
                />
                仅看差异或澄清项
              </label>
            </div>
            <div className="max-h-72 overflow-auto rounded-lg border">
              <table className="w-full text-left text-xs">
                <thead className="bg-muted sticky top-0">
                  <tr>
                    <th className="p-2">问法</th>
                    <th className="p-2">当前模型命中</th>
                    {compareModel && <th className="p-2">对比模型命中</th>}
                    <th className="p-2">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {rows
                    .filter((r) => {
                      if (!onlyIssues) return true;
                      const changed =
                        r.candidate &&
                        (r.base.agent !== r.candidate.agent ||
                          r.base.skill !== r.candidate.skill ||
                          r.base.state !== r.candidate.state);
                      return (
                        Boolean(changed) ||
                        r.base.state === "clarify" ||
                        r.base.state === "ambiguous"
                      );
                    })
                    .map((r, idx) => {
                      const changed =
                        r.candidate &&
                        (r.base.agent !== r.candidate.agent ||
                          r.base.skill !== r.candidate.skill ||
                          r.base.state !== r.candidate.state);
                      return (
                        <tr
                          key={idx}
                          className={
                            "border-t " + (changed ? "bg-amber-500/10" : "")
                          }
                        >
                          <td className="p-2 break-words">{r.question}</td>
                          <td className="p-2">
                            {label(state, r.base.agent, r.base.skill)} ·{" "}
                            {statusNames[r.base.state]} ·{" "}
                            {percent(r.base.score)}
                          </td>
                          {compareModel && r.candidate && (
                            <td className="p-2">
                              {label(
                                state,
                                r.candidate.agent,
                                r.candidate.skill,
                              )}{" "}
                              · {statusNames[r.candidate.state]} ·{" "}
                              {percent(r.candidate.score)}
                              {changed && (
                                <span className="ml-1 font-medium text-amber-700 dark:text-amber-300">
                                  （差异）
                                </span>
                              )}
                            </td>
                          )}
                          <td className="p-2">
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                correct(r.base.agent, r.base.skill, r.question)
                              }
                            >
                              纠正
                            </Button>
                          </td>
                        </tr>
                      );
                    })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </details>
  );
}
