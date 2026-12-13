"use client";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import { label, versionName, percent, type Props } from "./types";

export function Versions({ state, busy, save }: Props) {
  function activate(id: string) {
    if (
      window.confirm(
        "确认切换到" +
          versionName(id) +
          "？新请求将使用此版本，仍按实时权限调度。",
      )
    )
      void save("activate", { model_id: id, revision: state.revision });
  }
  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button disabled={busy} onClick={() => void save("train")}>
          训练候选模型
        </Button>
        <Button
          disabled={busy || !state.active}
          variant="outline"
          onClick={() => activate("")}
        >
          恢复内置模型
        </Button>
      </div>
      <p className="text-muted-foreground text-xs">
        仅使用已审核训练样本，按智能体和绑定技能分别学习。验证集请使用与训练集不同的真实业务问法并脱敏。训练完成后需手动启用。
      </p>
      {!state.versions.length && (
        <p>暂无训练版本，当前可使用智能体及技能的名称、描述和业务词匹配。</p>
      )}
      {state.versions.map((v) => {
        const r = v.summary.validation;
        return (
          <div className="space-y-3 rounded-xl border p-4" key={v.id}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <strong>
                {versionName(v.id)} · {v.summary.size} 条训练样本
              </strong>
              <Button
                variant="outline"
                disabled={busy || v.id === state.active}
                size="sm"
                onClick={() => activate(v.id)}
              >
                {v.id === state.active ? "使用中" : "启用此版本"}
              </Button>
            </div>
            <p className="text-muted-foreground text-xs">
              {new Date(v.created_at).toLocaleString()}
            </p>
            {r.total ? (
              <>
                <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                  <span>验证 {r.total} 条</span>
                  <span>智能体命中 {percent(r.agent_hits / r.total)}</span>
                  <span>联合命中 {percent(r.correct / r.total)}</span>
                  <span>
                    内置模型 {percent(v.summary.baseline.correct / r.total)}
                  </span>
                </div>
                <p>
                  无法确定智能体 {r.abstain} 条 · 误分配或技能错误{" "}
                  {r.total - r.correct - r.abstain} 条
                </p>
                {r.confusion.map(([a, s, b, t, n], i) => (
                  <p key={i} className="text-muted-foreground text-xs">
                    预期 {label(state, a, s)}，实际 {label(state, b, t)}，共 {n}{" "}
                    条
                  </p>
                ))}
              </>
            ) : (
              <p>未提供已审核的独立验证样本，暂时无法估计准确率。</p>
            )}
          </div>
        );
      })}
    </section>
  );
}

export function Policy({ state, busy, save }: Props) {
  const [policy, set] = useState(state.settings);
  return (
    <form
      className="max-w-3xl space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save(
          "policy",
          { settings: policy, revision: state.revision },
          "PUT",
        );
      }}
    >
      {(
        [
          ["enabled", "启用本地调度", "关闭后沿用原有会话和技能流程。"],
          [
            "auto_agents",
            "自动匹配应用智能体",
            "仅在通用聊天入口选择。手动打开的智能体保持不变。",
          ],
          [
            "auto_skills",
            "在应用智能体内匹配技能",
            "每轮仅加载最匹配的可用技能。明确指定技能时优先按用户选择。",
          ],
          [
            "inherit",
            "追问继承",
            "同账号同会话内，补充仍有权限的上一轮业务方向、期间及组织条件。",
          ],
          [
            "scheduled",
            "每日生成候选版本",
            "每小时检查一次。间隔满 24 小时且审核样本有变化时自动训练，发布仍需人工操作。",
          ],
        ] as const
      ).map(([key, name, hint]) => (
        <label className="flex items-start gap-3 border-b pb-3" key={key}>
          <input
            className="mt-1"
            type="checkbox"
            checked={policy[key]}
            onChange={(e) => set({ ...policy, [key]: e.target.checked })}
          />
          <div>
            <strong>{name}</strong>
            <p className="text-muted-foreground text-xs">{hint}</p>
          </div>
        </label>
      ))}
      <div className="grid gap-3 sm:grid-cols-2">
        <label>
          最低匹配分
          <Input
            type="number"
            required
            min={0.2}
            max={0.98}
            step={0.01}
            value={policy.threshold}
            onChange={(e) =>
              set({ ...policy, threshold: Number(e.target.value) })
            }
          />
        </label>
        <label>
          前两名最小分差
          <Input
            type="number"
            required
            min={0.01}
            max={0.35}
            step={0.01}
            value={policy.margin}
            onChange={(e) => set({ ...policy, margin: Number(e.target.value) })}
          />
        </label>
      </div>
      <Button disabled={busy}>保存调度策略</Button>
    </form>
  );
}
