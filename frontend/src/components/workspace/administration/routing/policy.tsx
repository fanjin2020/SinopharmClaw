"use client";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import { ReleaseGate } from "./governance";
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
        {state.active && (
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => {
              if (window.confirm("确认恢复上一代稳定模型？"))
                void save("rollback", { revision: state.revision });
            }}
          >
            回滚上一代
          </Button>
        )}
      </div>
      <p className="text-muted-foreground text-xs">
        SC-Router 在本机 CPU
        上学习已审核的问法和对应的智能体、技能。只有一类样本时使用相似度匹配。验证集请使用与训练集不同的真实业务问法并脱敏。训练完成后需手动启用。
      </p>
      {!state.versions.length && (
        <p>暂无训练版本，当前可使用智能体及技能的名称、描述和业务词匹配。</p>
      )}
      {state.versions.map((v) => {
        const r = v.summary.validation;
        const gated =
          v.engine_type === "sc_router_2_5" ||
          v.engine_type === "sc_router_bge" ||
          v.engine_type === "local_slm_lora";
        return (
          <div className="space-y-3 rounded-xl border p-4" key={v.id}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <strong>
                {versionName(v.id)} · {v.summary.size} 条训练样本
              </strong>
              {!gated && (
                <Button
                  variant="outline"
                  disabled={
                    busy || v.id === state.active || state.settings.router_v3
                  }
                  size="sm"
                  onClick={() => activate(v.id)}
                >
                  {v.id === state.active ? "使用中" : "启用此版本"}
                </Button>
              )}
            </div>
            {gated && (
              <ReleaseGate version={v} state={state} busy={busy} save={save} />
            )}
            <p className="text-muted-foreground text-xs">
              {new Date(v.created_at).toLocaleString()} ·{" "}
              {v.summary.algorithm ?? "旧版质心模型"}
              {v.summary.model_bytes !== undefined && (
                <>
                  {" "}
                  · {v.summary.classes} 类 ·{" "}
                  {(v.summary.model_bytes / 1024).toFixed(1)} KiB ·{" "}
                  {v.summary.epochs
                    ? "神经网络训练 " + v.summary.epochs + " 轮"
                    : "相似度匹配"}
                </>
              )}
            </p>
            {v.summary.projection && (
              <details className="rounded-lg border p-3 text-xs">
                <summary className="cursor-pointer font-medium">
                  算法与校准明细（
                  {v.summary.automatic ? "定时训练" : "手动训练"} · 新增审核问法{" "}
                  {v.summary.increment ?? 0} 条 · 可用纠错对{" "}
                  {v.summary.pair_count ?? 0} 组）
                </summary>
                <div className="mt-2 space-y-1">
                  <p>
                    投影 / 融合 / 校准 / 盲测分别为{" "}
                    {v.summary.projection.sizes.join(" / ")} 条
                  </p>
                  {v.summary.projection.sets.total ? (
                    <p>
                      盲测候选覆盖 {v.summary.projection.sets.hits}/
                      {v.summary.projection.sets.total} · 空集{" "}
                      {v.summary.projection.sets.empty} · 多项{" "}
                      {v.summary.projection.sets.multiple} · 单项误选{" "}
                      {v.summary.projection.sets.singleton_wrong}
                    </p>
                  ) : (
                    <p>尚无有效盲测，无法估计候选覆盖率。</p>
                  )}
                </div>
              </details>
            )}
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
                {!!v.summary.same_features && (
                  <p className="text-amber-700 dark:text-amber-300">
                    有 {v.summary.same_features}{" "}
                    条验证问法去掉时间等词后与训练问法相同，建议改用不同的业务表述复测。
                  </p>
                )}
                {v.summary.centroid && (
                  <div className="bg-muted/40 rounded-lg p-3">
                    <h3 className="mb-2 text-xs font-medium">
                      相同验证集上的智能体与技能联合命中
                    </h3>
                    {(
                      [
                        ["内置匹配", v.summary.baseline],
                        ["传统分类", v.summary.centroid],
                        ["当前候选", r],
                      ] as const
                    ).map(([title, e]) => (
                      <div
                        key={title}
                        className="grid grid-cols-[5rem_1fr_6rem] items-center gap-3 py-1"
                      >
                        <span>{title}</span>
                        <div className="bg-muted h-2 overflow-hidden rounded-full">
                          <div
                            className="h-full bg-teal-600"
                            style={{ width: percent(e.correct / e.total) }}
                          />
                        </div>
                        <span className="text-right tabular-nums">
                          {e.correct} / {e.total}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
                <p>
                  未命中或需要澄清 {r.abstain} 条 · 误分配或技能错误{" "}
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
  const [minimums, edit] = useState(state.settings.shadow_app_minimums ?? {});
  const applications = [
    ...new Set(state.agents.map((agent) => agent.app)),
  ].sort();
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
          [
            "router_v3",
            "启用 SC-Router 3",
            "先校验目录，再分配技能。候选通过回归与 24 小时旁路对比后，由管理员确认上线。",
          ],
          [
            "chat_choices",
            "聊天中确认候选技能",
            "普通文本存在歧义时，只展示当前有权使用的候选。选择仅对当前消息生效。",
          ],
          [
            "collect_signals",
            "记录调度反馈",
            "收集选择、投票、取消、重问、下钻与核验下载等事件，保留 30 天。仅用于辅助复核，未审核的问法不进入训练。",
          ],
          [
            "train_gated",
            "训练本地 BGE 候选",
            "需开启第三版和自动技能，准备本地编码器和已审核问法。定时检查累计新增 10 条有效训练样本或 10 组已审纠错后重训。",
          ],
          [
            "auto_release",
            "通过审核后自动启动旁路",
            "仅处理定时生成的 BGE 候选。须同时开启本地调度、第三版、自动技能、定时训练、自动回归与自动回滚。旁路至少观察 24 小时，切换生产版本仍需手动确认。",
          ],
          [
            "local_planner",
            "使用本机小模型规划",
            "第三版开启后对歧义、跨应用和复杂追问启用。需要本机推理服务。",
          ],
          [
            "auto_compose",
            "组合多个只读技能",
            "需开启第三版和自动技能。仅在全部步骤具备当前权限时执行，缺少授权或数据时整轮停止。",
          ],
          [
            "auto_evaluate",
            "定时训练后自动回归",
            "需开启第三版、自动技能和定时训练。按配置管理员的当前权限重跑已通过的只读标准用例。",
          ],
          [
            "auto_rollback",
            "上线异常时自动回滚",
            "新版本上线后 24 小时内，最近 100 次调度中至少有 20 次且无效计划达到 20% 时，复核权限后回到上一版本。",
          ],
          [
            "learn_routes",
            "启用已审核问法学习",
            "仅将匹配审核样本的执行结果用于锚点和错题重演，不采集聊天原文。",
          ],
          ["enabled", "启用本地调度", "关闭后沿用原有会话和技能流程。"],
          [
            "auto_agents",
            "自动匹配应用智能体",
            "仅在通用聊天入口选择。手动打开的智能体保持不变。",
          ],
          [
            "auto_skills",
            "在应用智能体内匹配技能",
            "仅加载选中的已授权技能。明确指定技能时优先按用户选择。",
          ],
          [
            "inherit",
            "追问继承",
            "同账号同会话内，补充仍有权限的上一轮业务方向、期间及组织条件。",
          ],
          [
            "scheduled",
            "定时生成候选版本",
            "每小时检查一次。常规模型间隔满 24 小时且审核样本有变化时训练，BGE 依新增审核量触发。",
          ],
        ] as const
      ).map(([key, name, hint]) => (
        <label className="flex items-start gap-3 border-b pb-3" key={key}>
          <input
            className="mt-1"
            type="checkbox"
            checked={
              key === "chat_choices" ? policy[key] !== false : !!policy[key]
            }
            onChange={(e) => set({ ...policy, [key]: e.target.checked })}
          />
          <div>
            <strong>{name}</strong>
            <p className="text-muted-foreground text-xs">{hint}</p>
          </div>
        </label>
      ))}
      <fieldset className="space-y-2 rounded-lg border p-3">
        <legend className="px-1 font-semibold">每应用最低有效样本数</legend>
        <p className="text-muted-foreground text-xs">
          请逐项登记业务负责人确认的门槛。调整数值需重新确认。未确认的应用不能上线，修改策略会停止现有旁路。
        </p>
        {applications.map((app) => {
          const value = minimums[app];
          const checked = policy.shadow_app_minimums?.[app] !== undefined;
          function confirmMinimum(approved: boolean) {
            const next = { ...policy.shadow_app_minimums };
            if (approved && value) next[app] = value;
            else delete next[app];
            set({ ...policy, shadow_app_minimums: next });
          }
          return (
            <div key={app} className="flex flex-wrap items-end gap-3">
              <label className="min-w-48 flex-1">
                {app}
                <Input
                  aria-label={app + " 最低有效样本数"}
                  type="number"
                  min={1}
                  max={1000000}
                  step={1}
                  value={value === 0 ? "" : (value ?? "")}
                  onChange={(event) => {
                    edit({ ...minimums, [app]: Number(event.target.value) });
                    confirmMinimum(false);
                  }}
                />
              </label>
              <label className="flex items-center gap-2 py-2 text-sm">
                <input
                  aria-label={app + " 业务负责人已确认"}
                  type="checkbox"
                  checked={checked}
                  disabled={!value}
                  onChange={(event) => confirmMinimum(event.target.checked)}
                />
                业务负责人已确认
              </label>
            </div>
          );
        })}
      </fieldset>
      <div className="grid gap-3 sm:grid-cols-2">
        <label>
          旁路最低有效样本数
          <Input
            type="number"
            required
            min={1}
            max={1000000}
            step={1}
            value={policy.shadow_min_samples ?? 20}
            onChange={(e) =>
              set({ ...policy, shadow_min_samples: Number(e.target.value) })
            }
          />
        </label>
        <label>
          旁路最低完成率（0.01 至 1）
          <Input
            type="number"
            required
            min={0.01}
            max={1}
            step={0.01}
            value={policy.shadow_min_coverage ?? 0.95}
            onChange={(e) =>
              set({ ...policy, shadow_min_coverage: Number(e.target.value) })
            }
          />
        </label>
        <label>
          调度追问回溯轮数
          <Input
            type="number"
            required
            min={0}
            max={500}
            step={1}
            value={policy.history_limit ?? 12}
            onChange={(e) =>
              set({ ...policy, history_limit: Number(e.target.value) })
            }
          />
        </label>
        <label>
          上一轮有效期（小时）
          <Input
            type="number"
            required
            min={1}
            max={168}
            step={1}
            value={policy.history_hours ?? 6}
            onChange={(e) =>
              set({ ...policy, history_hours: Number(e.target.value) })
            }
          />
        </label>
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
