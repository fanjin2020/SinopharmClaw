"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

type Review = { id: string; reason: string; skill: string; count: number };
type Status = {
  count: number;
  stages: [string, string][];
  practice: string[];
  tasks: Review[];
};
type Metrics = {
  reason?: string;
  target?: string;
  features?: number[];
  cosine?: number | null;
  unknown?: boolean;
  sizes?: number[];
  baseline?: number | null;
  candidate?: number | null;
  head?: boolean;
  ranker?: boolean;
  calibrated?: boolean;
  projection?: string;
  training_review?: {
    target_pairs: number;
    planning_pairs: number;
    candidate_only: boolean;
    planner_review: boolean;
  };
  dropped?: { duplicate?: number; held_out?: number; conflicting?: number };
  ablation?: { raw: number; fold: number; gated: number; n: number };
  preview?: { members: string[]; unknown: boolean };
  paired?: { wins: number; losses: number; delta_pp: number | null };
  conformal?: { available: boolean; n: number; k: number };
  sets?: {
    hits: number;
    total: number;
    singleton_count: number;
    singleton_wrong: number;
    mean_size: number | null;
    empty: number;
    multiple: number;
  };
};
const labels = [
  "字词覆盖",
  "检索",
  "语义",
  "样本原型",
  "投影分类",
  "短语",
  "历史",
  "代号",
];

export function Lab() {
  const [busy, setBusy] = useState(false);
  const [question, setQuestion] = useState("");
  const [run, setRun] = useState("");
  const [data, setData] = useState<Status>();
  const [stats, setStats] = useState<Metrics>();
  const [term, setTerm] = useState("");
  const [page, setPage] = useState(0);
  const members =
    stats?.preview?.members.filter((x) =>
      x.toLowerCase().includes(term.trim().toLowerCase()),
    ) ?? [];
  async function perform(path: string, close = false) {
    setBusy(true);
    try {
      if (path === "experiment" || path === "evaluate-offline") {
        setStats(undefined);
        setPage(0);
        setTerm("");
        setStats(
          await directoryApi<Metrics>(
            `dispatch/${path}`,
            "POST",
            question.trim() ? { question } : {},
          ),
        );
      } else {
        if (close)
          await directoryApi(`dispatch/diagnostics/review/${path}`, "POST", {});
        const build = path === "queue";
        setData(
          build
            ? await directoryApi<Status>(
                "dispatch/diagnostics/queue",
                "POST",
                {},
              )
            : await directoryApi<Status>(
                `dispatch/diagnostics?run_id=${encodeURIComponent(run)}`,
              ),
        );
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "诊断暂时不可用");
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="space-y-3 rounded-xl border p-4 text-sm">
      <summary className="cursor-pointer font-semibold">
        链路诊断、冷启动与离线实验
      </summary>
      <p>
        先发布已审核指标，再绑定技能并授权。用练习题检查分配、取消和澄清，最后单独准备真实审核样本与盲测题。实验不会切换生产模型。
      </p>
      <div className="flex flex-wrap gap-2">
        <Input
          className="max-w-72"
          value={run}
          onChange={(e) => setRun(e.target.value)}
          placeholder="选填运行编号，默认取最近一条"
        />
        <Button disabled={busy} onClick={() => void perform("report")}>
          查看诊断
        </Button>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => void perform("queue")}
        >
          整理待复核项
        </Button>
      </div>
      {data && (
        <>
          <p>
            近 30 天最多抽取最近 5000 条，当前可见 {data.count}{" "}
            条。只有已核验的工具回执才计为成功取数。
          </p>
          <div className="grid gap-2 md:grid-cols-3">
            {data.stages.map(([label, value]) => (
              <div key={label} className="rounded-lg border p-2">
                <b>{label}</b>　{value}
              </div>
            ))}
          </div>
          {data.tasks.map((t) => (
            <p key={t.id}>
              {t.skill} · {t.reason} · {t.count} 次{" "}
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void perform(t.id, true)}
              >
                已人工复核，不加入训练
              </Button>
            </p>
          ))}
          <details>
            <summary>合成练习题 · 仅供试问，禁止作为验收题</summary>
            {data.practice.map((q, i) => (
              <button
                key={i}
                className="block py-1 text-left hover:underline"
                disabled={busy}
                onClick={() => {
                  setStats(undefined);
                  setQuestion(q);
                }}
              >
                {q}
              </button>
            ))}
          </details>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <Input
          className="max-w-md"
          placeholder="输入试问，仅比较授权目录"
          value={question}
          disabled={busy}
          onChange={(e) => {
            setStats(undefined);
            setQuestion(e.target.value);
          }}
        />
        <Button
          disabled={busy || !question.trim()}
          onClick={() => void perform("experiment")}
        >
          查看八项特征
        </Button>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => void perform("evaluate-offline")}
        >
          {question.trim() ? "离线评估并预览试问集合" : "用审核样本离线评估"}
        </Button>
      </div>
      {busy && <p>正在处理，请稍候…</p>}
      {stats?.reason && <p>{stats.reason}</p>}
      {stats?.features && (
        <>
          <p>
            候选 {stats.target} ·{" "}
            {stats.cosine == null
              ? "语义模型不可用，只有词法信号"
              : "语义相似度 " + stats.cosine.toFixed(3)}{" "}
            {stats.unknown ? " · 建议澄清" : ""}
          </p>
          <p>
            {stats.features
              .map((v, i) => labels[i] + " " + v.toFixed(3))
              .join("　")}
          </p>
        </>
      )}
      {stats?.sizes && (
        <p>
          训练、融合、校准、盲测各 {stats.sizes.join(" / ")} 题。投影头
          {stats.head ? "已拟合" : "未拟合"}，融合
          {stats.ranker ? "已拟合" : "采用初始权重"}，
          {stats.calibrated ? "已校准" : "校准样本不足"}。基准与候选盲测命中数为{" "}
          {stats.baseline ?? "待测"} / {stats.candidate ?? "待测"}。
          {stats.training_review && (
            <span className="block">
              可复核的新增错派样本 {stats.training_review.target_pairs}{" "}
              组，规划样本 {stats.training_review.planning_pairs} 组。
              {stats.training_review.candidate_only
                ? "可复核候选排序器训练。"
                : ""}
              {stats.training_review.planner_review
                ? "可复核规划器训练条件。"
                : ""}
              不自动训练、外发或切换模型。
            </span>
          )}
          {stats.dropped && (
            <span className="block">
              已排除重复题 {stats.dropped.duplicate ?? 0} 条、与盲测同组的训练题{" "}
              {stats.dropped.held_out ?? 0} 条、标签冲突{" "}
              {stats.dropped.conflicting ?? 0} 条。
            </span>
          )}
          {stats.ablation && (
            <span className="block">
              同一批 {stats.ablation.n} 道盲测题，原向量原型命中{" "}
              {stats.ablation.raw} 题，折叠分类头命中 {stats.ablation.fold}{" "}
              题，门控投影头命中 {stats.ablation.gated} 题。
            </span>
          )}
          {stats.paired && (
            <span className="block">
              相对实验初始权重多答对 {stats.paired.wins} 题、少答对{" "}
              {stats.paired.losses} 题，净差{" "}
              {stats.paired.delta_pp == null
                ? "待测"
                : stats.paired.delta_pp.toFixed(2) + " 个百分点"}
              。仅作离线对照。
            </span>
          )}
          {stats.conformal && stats.sets && (
            <span className="block">
              {stats.projection === "gated" ? "门控投影" : "固定折叠"} ·
              独立校准 {stats.conformal.n} 题，分位序号 {stats.conformal.k}。
              {stats.conformal.available && stats.sets.total > 0
                ? "真目标入集 " +
                  stats.sets.hits +
                  "/" +
                  stats.sets.total +
                  "。单项集合 " +
                  stats.sets.singleton_count +
                  " 题，其中 " +
                  stats.sets.singleton_wrong +
                  " 题错误。空集 " +
                  stats.sets.empty +
                  " 题，多项 " +
                  stats.sets.multiple +
                  " 题，平均集合大小 " +
                  (stats.sets.mean_size?.toFixed(2) ?? "待测") +
                  "。"
                : "校准或盲测样本不足。"}
              集合覆盖与实际自动执行误派分别验收。
            </span>
          )}
        </p>
      )}
      {stats?.preview && (
        <div className="space-y-2 rounded-lg border p-3">
          <p>
            试问集合共 {stats.preview.members.length} 项，当前匹配{" "}
            {members.length} 项。
            {stats.preview.unknown ? "信号不足，请澄清。" : ""}仅预览，不执行。
          </p>
          <Input
            placeholder="在候选集合内搜索"
            value={term}
            onChange={(e) => {
              setTerm(e.target.value);
              setPage(0);
            }}
          />
          {members.slice(page * 5, page * 5 + 5).map((name) => (
            <p className="break-all" key={name}>
              {name}
            </p>
          ))}
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={page === 0}
              onClick={() => setPage(page - 1)}
            >
              上一页
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={(page + 1) * 5 >= members.length}
              onClick={() => setPage(page + 1)}
            >
              下一页
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => setStats(undefined)}
            >
              关闭集合
            </Button>
          </div>
        </div>
      )}
    </details>
  );
}
