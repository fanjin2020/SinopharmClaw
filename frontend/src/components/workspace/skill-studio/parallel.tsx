"use client";
import { useState } from "react";

import { Button } from "@/components/ui/button";

import { api } from "./api";
import { month, field } from "./fields";

type Target = { app: string; agent: string; key: string; title: string };
type Comparison = {
  month: string;
  heads: { name: string; unit: string; proof: string }[];
  rows: {
    company: string;
    values: { state: string; value: string | null; id?: string }[];
  }[];
  suggest: boolean;
  coverage?: { companies: number; departments: number; comparable: number };
};

export function Parallel() {
  const [opts, setOpts] = useState<Target[]>([]);
  const [left, setLeft] = useState("");
  const [right, setRight] = useState("");
  const [period, setPeriod] = useState(month());
  const [data, setData] = useState<Comparison>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [proposed, setProposed] = useState(false);
  function comparisonInput() {
    function target(i: string) {
      const row = opts[Number(i)]!;
      return { app: row.app, key: row.key, agent: row.agent };
    }
    return { month: period, left: target(left), right: target(right) };
  }
  async function action(load: boolean) {
    setBusy(true);
    setError("");
    setData(undefined);
    setProposed(false);
    try {
      if (load) {
        setLeft("");
        setRight("");
        setOpts([]);
        const choices = await api<Target[]>("/compare/options");
        setOpts(choices);
        if (new Set(choices.map((x) => x.app)).size < 2)
          setError(
            "暂无两个不同应用的可用技能。请分别发布只含一个指标且按公司分组的技能。",
          );
      } else {
        setData(await api<Comparison>("/compare", comparisonInput()));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "本次未交付对比结果");
    } finally {
      setBusy(false);
    }
  }
  async function propose() {
    if (!data?.suggest || busy || proposed) return;
    setBusy(true);
    setError("");
    try {
      await api("/compare/proposal", comparisonInput());
      setProposed(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "提交联合指标提案失败");
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="rounded-xl border p-4 text-sm">
      <summary className="cursor-pointer font-medium">跨应用并列对比</summary>
      <p className="my-3">
        同月、同一授权范围。两边各自取数并保留单位。缺数不补零，计算比率需另审联合指标。
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => void action(true)}
        >
          加载可用技能
        </Button>
        {[left, right].map((v, n) => (
          <select
            key={n}
            aria-label={n ? "右侧技能" : "左侧技能"}
            className={field + " max-w-72"}
            value={v}
            disabled={busy}
            onChange={(e) => {
              setData(undefined);
              if (n) setRight(e.target.value);
              else {
                setLeft(e.target.value);
                setRight("");
              }
            }}
          >
            <option value="">选择{n ? "右" : "左"}侧技能</option>
            {opts.map((x, i) => (
              <option
                key={i}
                value={i}
                disabled={
                  !!n && left !== "" && opts[Number(left)]?.app === x.app
                }
              >
                {x.title}
              </option>
            ))}
          </select>
        ))}
        <input
          className={field + " max-w-44"}
          type="month"
          value={period}
          disabled={busy}
          onChange={(e) => {
            setPeriod(e.target.value);
            setData(undefined);
          }}
        />
        <Button
          disabled={busy || !period || !left || !right}
          onClick={() => void action(false)}
        >
          并列查看
        </Button>
      </div>
      {error && (
        <p role="status" className="mt-3">
          {error}
        </p>
      )}
      {data && (
        <div className="mt-4 max-h-96 overflow-auto">
          {data.coverage && (
            <p className="text-muted-foreground mb-2 text-sm">
              双方范围一致，共 {data.coverage.companies} 家公司、
              {
                data.coverage.departments
              } 个部门节点。双方都有可见数值的公司 {data.coverage.comparable}{" "}
              家，缺值不补零。
            </p>
          )}
          <table className="w-full text-left">
            <thead>
              <tr>
                <th>公司编码 · {data.month}</th>
                {data.heads.map((x) => (
                  <th key={x.proof}>
                    {x.name}（{x.unit}）<br />
                    核验号 {x.proof}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((row) => (
                <tr key={row.company} className="border-t">
                  <td>{row.company}</td>
                  {row.values.map((v, i) => (
                    <td key={i} className="py-2">
                      {v.value ??
                        (v.state === "pending"
                          ? "待结账"
                          : v.state === "undefined"
                            ? "不可计算"
                            : "无可披露数据")}{" "}
                      {v.id && <small>{v.id}</small>}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          {data.suggest && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {proposed ? (
                <p role="status">
                  提案已登记，可在左侧技能所属应用的联合指标页办理。
                </p>
              ) : (
                <>
                  <p>
                    你近 30 天多次使用该组合，可向左侧技能所属应用提交提案。
                  </p>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy}
                    onClick={() => void propose()}
                  >
                    提交联合指标提案
                  </Button>
                </>
              )}
            </div>
          )}
        </div>
      )}
    </details>
  );
}
