"use client";

import { Route } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { directoryApi } from "@/core/organization/directory";

import { BatchPreview } from "./batch-preview-panel";
import { DispatchEventsPanel, DispatchReadinessBanner } from "./events-panel";
import { Preferences } from "./governance";
import { Lab } from "./lab";
import { Monitor } from "./monitor";
import { Policy, Versions } from "./policy";
import { Preview } from "./preview-panel";
import { SampleManager } from "./samples";
import { versionName, type Props, type State } from "./types";

const tabs = [
  "调度测试",
  "能力目录",
  "训练样本",
  "模型版本",
  "偏好审核",
  "调度记录",
  "效果监控",
  "策略设置",
] as const;
type Tab = (typeof tabs)[number];

export function DispatchConsole() {
  const [state, setState] = useState<State>();
  const samples = useSearchParams()?.get("tab") === "samples";
  const [tab, select] = useState<Tab>(samples ? "训练样本" : "调度测试");
  const [advanced, expand] = useState(samples);
  const daily: Tab[] = ["调度测试", "调度记录", "效果监控"];
  const [error, fail] = useState("");
  const [busy, pending] = useState(false);
  const [prefill, fill] = useState<{
    agent_id: string;
    skill: string;
    question: string;
    event_id?: string;
  }>({ agent_id: "", skill: "", question: "" });

  function correct(
    agent_id: string,
    skill: string,
    question: string,
    event_id?: string,
  ) {
    fill({ agent_id, skill, question, event_id });
    expand(true);
    select("训练样本");
  }

  useEffect(() => {
    const stop = new AbortController();
    void directoryApi<State>("dispatch", "GET", undefined, stop.signal)
      .then((s) => {
        if (!stop.signal.aborted) setState(s);
      })
      .catch((e: unknown) => {
        if (!stop.signal.aborted)
          fail(e instanceof Error ? e.message : "加载失败");
      });
    return () => stop.abort();
  }, []);

  const save: Props["save"] = async (...[path, body, method]) => {
    if (busy) return false;
    pending(true);
    fail("");
    try {
      const result = path
        ? method === "PUT"
          ? await directoryApi<{ count?: number; skipped?: number }>(
              `dispatch/${path}`,
              method,
              body,
            )
          : await directoryApi<{ count?: number; skipped?: number }>(
              `dispatch/${path}`,
              "POST",
              body,
            )
        : undefined;
      setState(await directoryApi<State>("dispatch"));
      if (path)
        toast.success(
          path === "evolve/run"
            ? "重演完成，新增 " + (result?.count ?? 0) + " 条待审偏好对"
            : path === "train"
              ? "训练完成，请核对验证集结果后启用"
              : path === "samples/import"
                ? "已送审 " +
                  (result?.count ?? 0) +
                  " 条，跳过重复 " +
                  (result?.skipped ?? 0) +
                  " 条"
                : "配置已更新",
        );
      return true;
    } catch (e) {
      fail(e instanceof Error ? e.message : "操作失败，请刷新确认");
      return false;
    } finally {
      pending(false);
    }
  };

  return (
    <div className="space-y-5 text-sm">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <Route size={22} />
            智能调度中心
          </h1>
          <p className="text-muted-foreground mt-1">
            按应用权限选择智能体，再选择本轮需要的技能
          </p>
        </div>
        <Button
          variant="outline"
          disabled={busy}
          size="sm"
          onClick={() => void save("")}
        >
          刷新
        </Button>
      </header>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {state ? (
        <>
          <div className="bg-muted/40 grid grid-cols-2 gap-4 rounded-xl border p-4 md:grid-cols-4">
            {[
              ["自动调度", state.settings.enabled ? "已开启" : "已关闭"],
              ["当前模型", versionName(state.active)],
              [
                "可用智能体 / 技能绑定",
                state.agents.length +
                  " / " +
                  state.agents.reduce(
                    (n, a) => n + Object.keys(a.skills).length,
                    0,
                  ),
              ],
              ["待审核样本", state.samples.filter((s) => !s.approved).length],
            ].map(([title, value]) => (
              <div key={title}>
                <p className="text-muted-foreground text-xs">{title}</p>
                <strong className="mt-1 block text-base">{value}</strong>
              </div>
            ))}
          </div>
          <DispatchReadinessBanner
            state={state}
            onOpenPolicy={() => {
              expand(true);
              select("策略设置");
            }}
          />
          <nav
            aria-label="调度功能"
            className="flex flex-wrap gap-1 border-b pb-2"
          >
            {(advanced
              ? [...daily, ...tabs.filter((t) => !daily.includes(t))]
              : daily
            ).map((t) => (
              <Button
                disabled={busy}
                key={t}
                size="sm"
                variant={tab === t ? "secondary" : "ghost"}
                aria-pressed={tab === t}
                onClick={() => {
                  if (t === "训练样本")
                    fill({ agent_id: "", skill: "", question: "" });
                  select(t);
                }}
              >
                {t === "调度测试"
                  ? "试问与诊断"
                  : t === "效果监控"
                    ? "运行情况"
                    : t === "调度记录"
                      ? "待纠正问题"
                      : t}
              </Button>
            ))}
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              aria-expanded={advanced}
              onClick={() => {
                if (advanced && !daily.includes(tab)) select("调度测试");
                expand(!advanced);
              }}
            >
              {advanced ? "收起高级管理" : "高级管理"}
            </Button>
          </nav>
          {!state.agents.length && (
            <p className="text-muted-foreground">
              当前没有可调度的智能体。请核对应用成员、角色、智能体分配和自动调度设置。
            </p>
          )}
          {tab === "调度测试" && (
            <>
              <Preview state={state} correct={correct} />
              <BatchPreview state={state} correct={correct} />
              <Lab />
            </>
          )}
          {tab === "能力目录" && (
            <div className="grid gap-3 xl:grid-cols-2">
              {state.agents.map((a) => (
                <section className="space-y-2 rounded-xl border p-4" key={a.id}>
                  <h3 className="font-semibold">{a.name}</h3>
                  <p className="text-muted-foreground text-xs break-words">
                    {a.description}
                  </p>
                  {Object.entries(a.skills).map(([name, desc]) => (
                    <details key={name} className="border-t pt-2">
                      <summary className="cursor-pointer break-all">
                        {name}
                      </summary>
                      <p className="text-muted-foreground py-2">{desc}</p>
                    </details>
                  ))}
                  {!Object.keys(a.skills).length && <p>未绑定可用技能</p>}
                </section>
              ))}
            </div>
          )}
          {tab === "训练样本" && (
            <SampleManager
              state={state}
              busy={busy}
              save={save}
              initial={prefill}
            />
          )}
          {tab === "偏好审核" && (
            <Preferences state={state} busy={busy} save={save} />
          )}
          {tab === "模型版本" && (
            <Versions state={state} busy={busy} save={save} />
          )}
          {tab === "策略设置" && (
            <Policy
              key={state.revision}
              state={state}
              busy={busy}
              save={save}
            />
          )}
          {tab === "效果监控" && <Monitor key={state.revision} />}
          {tab === "调度记录" && (
            <DispatchEventsPanel state={state} busy={busy} correct={correct} />
          )}
        </>
      ) : (
        !error && <p role="status">正在加载可用能力…</p>
      )}
    </div>
  );
}
