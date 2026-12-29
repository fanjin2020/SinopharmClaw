import { ArrowUp, ArrowDown, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";

import {
  api,
  type Blueprint,
  type Context,
  type Draft,
  type Version,
  type Step,
  type Case,
} from "./api";
import { BlueprintDiff, describeCase } from "./blueprint-diff";
import { field, month, panel, split } from "./fields";
import { InterviewPanel } from "./interview";
import {
  type AuthoringState,
  interviewFields,
  labels,
} from "./interview-edits";
import { MetricRequest } from "./metric-request";
import { TrialPanel } from "./trial";

const blank: Blueprint = {
  title: "",
  purpose: "",
  steps: [],
  rules: [],
  questions: [],
  references: [],
  cases: [],
};

function invalidRanking({ ranking, limit = 10 }: Step) {
  return !!ranking && (!Number.isInteger(limit) || limit < 1 || limit > 80);
}

export function Builder({
  context,
  initial,
  initialRequest,
  onClose,
}: {
  context: Context;
  initial?: Draft;
  initialRequest?: string;
  onClose: () => void;
}) {
  const { data, root, run, busy, reload } = context;
  const [record, setRecord] = useState(initial);
  const [editing, setEditing] = useState<AuthoringState>({
    body: initial?.body ?? blank,
    comparison: "",
    manual: [],
    conflicts: [],
  });
  const { body, comparison, conflicts } = editing;
  const [expectation, setExpectation] = useState<
    "" | Exclude<Case["expected"], "mixed">
  >("");
  const [query, setQuery] = useState("");
  const [history, setHistory] = useState<Version>();
  const [agentId, setAgent] = useState(
    data.agents.length === 1 ? (data.agents[0]?.id ?? "") : "",
  );
  const [auto, setAuto] = useState(false);
  const [passed, setPassed] = useState(false);
  const [notice, setNotice] = useState("");
  const [ticket, setTicket] = useState("");
  const agent = data.agents.find((a) => a.id === agentId);
  const clean = !!record && record.body === body;
  function update(next: AuthoringState, message = "") {
    setEditing(next);
    setPassed(false);
    setNotice(message);
    setTicket("");
  }
  function change(patch: Partial<Blueprint>) {
    // 手写内容单独标记，访谈不能把整份候选直接盖在未保存的编辑上。
    update({
      ...editing,
      body: { ...body, ...patch },
      manual: interviewFields.filter(
        (k) => editing.manual.includes(k) || k in patch,
      ),
      conflicts: conflicts.filter((k) => !(k in patch)),
    });
  }
  function step(index: number, patch: Partial<Step>) {
    change({
      steps: body.steps.map((s, i) => (i === index ? { ...s, ...patch } : s)),
    });
  }
  function move(index: number, dir: number) {
    const next = body.steps.slice();
    const item = next.splice(index, 1)[0];
    if (item) {
      next.splice(index + dir, 0, item);
      change({ steps: next });
    }
  }
  const invalidLimit = body.steps.some(invalidRanking);
  const ready = Boolean(
    !invalidLimit &&
    body.steps.length > 0 &&
    body.title.trim() &&
    body.purpose.trim().length >= 2,
  );
  const normalized = {
    ...body,
    rules: split(body.rules.join("\n")),
    questions: split(body.questions.join("\n")),
  };
  async function persist() {
    if (clean) return record;
    const saved = await api<Draft>(`${root}/drafts`, {
      // 首次试跑只保存作者已确认的用例，结果出来后再决定是否记录预期。
      body: normalized,
      draft_id: record?.id,
      revision: record?.revision ?? 0,
    });
    setRecord(saved);
    setEditing({ ...editing, body: saved.body });
    setPassed(false);
    setHistory(undefined);
    setNotice("已保存修订 " + saved.revision);
    await reload();
    return saved;
  }
  const save = () =>
    run(async () => {
      await persist();
    });
  const apply = () =>
    run(async () => {
      if (!record || !agent || conflicts.length || !body.cases.length) return;
      const id =
        ticket ||
        Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) =>
          v.toString(16).padStart(2, "0"),
        ).join("");
      setTicket(id);
      await api(`${root}/drafts/${record.id}/submit`, {
        agent_id: agent.id,
        revision: record.revision,
        ticket: id,
        automatic: auto,
      });
      setNotice("已提交，在审批与版本中查看进度。");
      setPassed(false);
      await reload();
    });
  return (
    <fieldset
      data-review-draft={initial?.id}
      disabled={busy}
      className="min-w-0 space-y-4"
    >
      <p className="text-muted-foreground text-sm">
        1 描述需求或手选指标 → 2 试跑与核数 → 3 申请共享
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="outline" size="sm" onClick={onClose}>
          草稿列表
        </Button>
        <h2 className="mr-auto font-semibold">
          {record ? "修订 " + record.revision : "创建业务技能"}
          {clean ? "" : " · 未保存"}
        </h2>
        {notice && (
          <span
            role="status"
            className="text-sm text-teal-700 dark:text-teal-300"
          >
            {notice}
          </span>
        )}
        <Button disabled={busy || !ready || clean} onClick={() => void save()}>
          保存修订
        </Button>
      </div>
      <div
        className="flex flex-wrap items-center gap-2 text-xs"
        aria-label="上线准备度"
      >
        {[
          {
            label: "① 名称与任务",
            done: Boolean(body.title.trim() && body.purpose.trim().length >= 2),
          },
          {
            label: `② 分析指标（${body.steps.length}/6）`,
            done: body.steps.length > 0,
          },
          {
            label: "③ 本人试跑核验",
            done: passed && clean && !!body.cases.length,
          },
          {
            label: "④ 目标智能体",
            done: Boolean(agent),
          },
        ].map((item) => (
          <span
            key={item.label}
            className={
              "rounded-full border px-2.5 py-0.5 " +
              (item.done
                ? "border-teal-600/40 bg-teal-600/10 text-teal-700 dark:text-teal-300"
                : "text-muted-foreground")
            }
          >
            {item.done ? "✓ " : "○ "}
            {item.label}
          </span>
        ))}
      </div>
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(220px,0.7fr)_minmax(360px,1.4fr)_minmax(350px,1fr)]">
        <section className={panel}>
          <h3 className="font-semibold">可用指标</h3>
          <input
            className={field}
            type="search"
            aria-label="搜索可用指标"
            placeholder="搜索名称或含义"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {data.assets.length === 0 && (
            <>
              <p className="text-muted-foreground text-sm">
                没有可用指标，请检查角色和资产发布状态。
              </p>
              <MetricRequest />
            </>
          )}
          <div className="max-h-[60vh] space-y-3 overflow-y-auto">
            {data.assets
              .filter((a) => (a.name + a.meaning).includes(query))
              .map((a) => (
                <article
                  key={a.id + "/" + a.version}
                  className="space-y-2 rounded-lg border p-3 text-sm"
                >
                  <div className="flex items-center justify-between">
                    <b>{a.name}</b>
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={"添加" + a.name}
                      disabled={
                        a.enabled === false ||
                        a.stale === true ||
                        body.steps.length >= 6 ||
                        body.steps.some((s) => s.asset_id === a.id)
                      }
                      onClick={() =>
                        change({
                          steps: [
                            ...body.steps,
                            {
                              asset_id: a.id,
                              version: a.version,
                              group: "",
                              chart: "table",
                            },
                          ],
                        })
                      }
                    >
                      <Plus size={15} />
                    </Button>
                  </div>
                  <p>{a.meaning}</p>
                  <p className="text-muted-foreground text-xs">
                    V{a.version} · {a.unit} · {a.groups.join(" / ") || "仅汇总"}{" "}
                    ·{" "}
                    {a.closed_through
                      ? "已关账至 " + a.closed_through
                      : "关账状态未知"}
                  </p>
                </article>
              ))}
          </div>
        </section>
        <div className="min-w-0 space-y-4">
          <InterviewPanel
            key={root}
            context={context}
            initialRequest={initialRequest}
            record={record}
            value={editing}
            normalized={normalized}
            ready={ready}
            invalidLimit={invalidLimit}
            onApply={update}
          />
          <section data-review-field="steps" className={panel + " text-sm"}>
            <h3 className="font-semibold">技能与规则</h3>
            {!!conflicts.length && (
              <p role="alert">
                已保留原文。请核对并修正
                {conflicts.map((k) => labels[k]).join("、")}后再提交审核。
              </p>
            )}
            <label className="block space-y-1">
              技能名称
              <input
                maxLength={80}
                className={field}
                value={body.title}
                onChange={(e) => change({ title: e.target.value })}
              />
            </label>
            <label data-review-field="purpose" className="block space-y-1">
              业务任务
              <textarea
                maxLength={600}
                className={field}
                value={body.purpose}
                onChange={(e) => change({ purpose: e.target.value })}
              />
            </label>
            {!body.steps.length && (
              <p className="text-muted-foreground">
                从左侧添加 1 至 6 项指标，或先描述需求。
              </p>
            )}
            {body.steps.map((s, i) => {
              const a = data.assets.find(
                (v) => v.id === s.asset_id && v.version === s.version,
              );
              return (
                <div
                  key={s.asset_id}
                  className="space-y-3 rounded-lg border p-3"
                >
                  <div className="flex items-center gap-1">
                    <b className="mr-auto">
                      {i + 1}. {a?.name ?? "口径已不可用"} · V{s.version}
                    </b>
                    <Button
                      aria-label="上移"
                      variant="ghost"
                      size="icon"
                      disabled={!i}
                      onClick={() => move(i, -1)}
                    >
                      <ArrowUp />
                    </Button>
                    <Button
                      aria-label="下移"
                      variant="ghost"
                      size="icon"
                      disabled={i === body.steps.length - 1}
                      onClick={() => move(i, 1)}
                    >
                      <ArrowDown />
                    </Button>
                    <Button
                      aria-label="移除指标"
                      variant="ghost"
                      size="icon"
                      onClick={() =>
                        change({ steps: body.steps.filter((_, n) => n !== i) })
                      }
                    >
                      <Trash2 />
                    </Button>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <select
                      aria-label="分组"
                      className={field}
                      value={s.group}
                      onChange={(e) =>
                        step(i, {
                          group: e.target.value,
                          distribution: false,
                          diagnostics: false,
                          ranking: "",
                          limit: undefined,
                        })
                      }
                    >
                      <option value="">授权汇总</option>
                      {a?.groups.map((g) => (
                        <option key={g} value={g}>
                          按{g}
                        </option>
                      ))}
                    </select>
                    <select
                      className={field}
                      aria-label="图表样式"
                      value={s.chart}
                      onChange={(e) =>
                        step(i, { chart: e.target.value as Step["chart"] })
                      }
                    >
                      <option value="table">表格</option>
                      <option value="bar">柱状图</option>
                      <option value="pie">饼图</option>
                      <option value="trend">折线趋势</option>
                      <option value="diverging">正负变化柱图</option>
                      <option value="dual">金额与变化率双轴图</option>
                      <option value="stacked">结构堆叠图</option>
                    </select>
                  </div>
                  {s.group && (
                    <details
                      className="rounded-md border p-2"
                      open={[s.ranking, s.diagnostics, s.distribution].some(
                        Boolean,
                      )}
                    >
                      <summary className="text-muted-foreground cursor-pointer text-xs">
                        高阶分析（排名、结构占比与异常诊断）
                      </summary>
                      <div className="mt-2 grid gap-2 sm:grid-cols-2">
                        <select
                          className={field}
                          aria-label="排名顺序"
                          value={s.ranking ?? ""}
                          onChange={(e) =>
                            step(i, {
                              ranking: e.target.value as Step["ranking"],
                              limit: e.target.value ? s.limit : undefined,
                              diagnostics: false,
                            })
                          }
                        >
                          <option value="">全部可见组</option>
                          <option value="top">从高到低</option>
                          <option value="bottom">从低到高</option>
                        </select>
                        {s.ranking && (
                          <label>
                            显示组数
                            <input
                              className={field}
                              type="number"
                              min={1}
                              max={80}
                              aria-invalid={invalidRanking(s)}
                              value={s.limit ?? 10}
                              onChange={(e) =>
                                step(i, { limit: Number(e.target.value) })
                              }
                            />
                            {invalidRanking(s) && (
                              <span
                                role="alert"
                                className="text-destructive block"
                              >
                                请输入 1 到 80 之间的整数，再继续访谈或保存。
                              </span>
                            )}
                          </label>
                        )}
                        {s.group === "公司" && !s.ranking && (
                          <label>
                            <input
                              type="checkbox"
                              checked={s.diagnostics ?? false}
                              onChange={(e) =>
                                step(i, { diagnostics: e.target.checked })
                              }
                            />{" "}
                            复核统计偏离与净变化贡献（仅公司合计，需完整分组）
                          </label>
                        )}
                        {s.group === "公司" && (
                          <label>
                            <input
                              type="checkbox"
                              checked={s.distribution ?? false}
                              onChange={(e) =>
                                step(i, { distribution: e.target.checked })
                              }
                            />{" "}
                            同时查看合计、结构和累计占比（仅可加指标）
                          </label>
                        )}
                      </div>
                    </details>
                  )}
                  {body.steps.length > 1 && (
                    <details>
                      <summary className="cursor-pointer">
                        比较期量价分解
                      </summary>
                      <select
                        className={field}
                        aria-label="数量指标"
                        value={s.factor_asset ?? ""}
                        onChange={(e) =>
                          step(i, { factor_asset: e.target.value || null })
                        }
                      >
                        <option value="">不分解</option>
                        {body.steps
                          .filter((v) => v !== s && v.group === s.group)
                          .map((v) => (
                            <option key={v.asset_id} value={v.asset_id}>
                              {
                                data.assets.find(
                                  (a) =>
                                    a.id === v.asset_id &&
                                    a.version === v.version,
                                )?.name
                              }
                            </option>
                          ))}
                      </select>
                      <select
                        className={field}
                        value={s.method ?? "midpoint"}
                        aria-label="贡献算法"
                        onChange={(e) =>
                          step(i, { method: e.target.value as Step["method"] })
                        }
                      >
                        <option value="midpoint">对称分解</option>
                        <option value="lmdi">对数平均分解（仅正数）</option>
                      </select>
                      <p>
                        选择同口径的数量指标作为分母。贡献为数学分解，不代表因果关系。
                      </p>
                    </details>
                  )}
                  {s.chart !== "table" && (
                    <p className="text-muted-foreground text-xs">
                      缺数、精度超限或超过 24
                      组时仅保留证据表。双轴图需要比较期，堆叠图需要完整可加结构。
                    </p>
                  )}
                </div>
              );
            })}
            {(["rules", "questions"] as const).map((k) => (
              <label key={k} data-review-field={k} className="block space-y-1">
                {k === "rules" ? "报告规则" : "调度问法"}（每行一条）
                <textarea
                  className={field}
                  value={body[k].join("\n")}
                  placeholder={
                    k === "rules"
                      ? "描述关注重点，不在此处配置数据权限"
                      : "只填写脱敏示例，发布后进入待审核区"
                  }
                  onChange={(e) => change({ [k]: e.target.value.split("\n") })}
                />
              </label>
            ))}
            {data.documents.length > 0 && (
              <fieldset data-review-field="references" className="space-y-1">
                <legend>适用制度</legend>
                {data.documents.map((d) => (
                  <label key={d.document + d.edition} className="flex gap-2">
                    <input
                      type="checkbox"
                      checked={body.references.some(
                        (r) =>
                          r.dataset === d.dataset && r.document === d.document,
                      )}
                      onChange={(e) =>
                        change({
                          references: e.target.checked
                            ? [...body.references, d]
                            : body.references.filter(
                                (r) =>
                                  r.dataset !== d.dataset ||
                                  r.document !== d.document,
                              ),
                        })
                      }
                    />
                    {d.edition} · {d.valid_from} 至 {d.valid_until}
                  </label>
                ))}
              </fieldset>
            )}
          </section>
          <section data-review-field="cases" className={panel}>
            <h3 className="font-semibold">回归案例</h3>
            <p className="text-muted-foreground text-xs">
              共享前至少验证一个月份。按单月、全部授权公司核验，不比较、不截断排名。手动添加仅核对整体状态，试跑后可保存逐组预期。
            </p>
            {body.cases.map((c, i) => {
              const patch = (p: Partial<Case>) =>
                change({
                  cases: body.cases.map((v, n) =>
                    n === i ? { ...v, ...p } : v,
                  ),
                });
              return (
                <div className="flex flex-wrap gap-2" key={i}>
                  <input
                    aria-label="回归月份"
                    type="month"
                    className={field + " flex-1"}
                    value={c.month}
                    disabled={!!c.states?.length}
                    onChange={(e) => patch({ month: e.target.value })}
                  />
                  <select
                    aria-label="预期状态"
                    className={field + " flex-1"}
                    value={c.expected}
                    disabled={!!c.states?.length}
                    onChange={(e) =>
                      patch({ expected: e.target.value as Case["expected"] })
                    }
                  >
                    <option value="available">有值</option>
                    <option value="empty">无可用值</option>
                    <option value="pending">待结账</option>
                    {c.expected === "mixed" && (
                      <option value="mixed">混合结果</option>
                    )}
                  </select>
                  <Button
                    variant="ghost"
                    aria-label="移除案例"
                    size="icon"
                    onClick={() =>
                      change({ cases: body.cases.filter((_, n) => n !== i) })
                    }
                  >
                    <Trash2 />
                  </Button>
                  {!!c.states?.length && (
                    <details className="text-muted-foreground w-full">
                      <summary className="cursor-pointer">
                        逐组核对 {c.states.length} 格
                      </summary>
                      {describeCase(c, data.assets).map((line) => (
                        <p key={line}>{line}</p>
                      ))}
                      <p>修改预期请重新试算并更新该月用例。</p>
                    </details>
                  )}
                </div>
              );
            })}
            <div className="flex flex-wrap items-center gap-2">
              <select
                className={field + " flex-1"}
                aria-label="新案例预期状态"
                value={expectation}
                onChange={(e) =>
                  setExpectation(e.target.value as typeof expectation)
                }
              >
                <option value="">先选择预期状态</option>
                <option value="available">有值</option>
                <option value="empty">无可用值</option>
                <option value="pending">待结账</option>
              </select>
              <Button
                variant="outline"
                size="sm"
                disabled={body.cases.length >= 5 || !expectation}
                onClick={() => {
                  if (!expectation) return;
                  change({
                    cases: [
                      ...body.cases,
                      { month: month(), expected: expectation },
                    ],
                  });
                  setExpectation("");
                }}
              >
                添加案例
              </Button>
            </div>
          </section>
        </div>
        <div className="min-w-0 space-y-4">
          <section className={panel}>
            <h3 className="font-semibold">在线试跑</h3>
            <TrialPanel
              saveForTrial={ready ? persist : undefined}
              cases={body.cases}
              context={context}
              record={clean ? record : undefined}
              steps={body.steps}
              onPassed={setPassed}
              onAddCase={(candidate) => {
                const exists = body.cases.some(
                  (c) => c.month === candidate.month,
                );
                if (!exists && body.cases.length >= 5) return;
                change({
                  cases: exists
                    ? body.cases.map((c) =>
                        c.month === candidate.month ? candidate : c,
                      )
                    : [...body.cases, candidate],
                });
                setNotice(
                  `已更新 ${candidate.month} 逐组预期，请保存并重新试跑。`,
                );
              }}
              comparisonControl={{
                value: comparison,
                onChange: (next) => update({ ...editing, comparison: next }),
              }}
            />
          </section>
          <section data-review-field="submit" className={panel + " text-sm"}>
            <h3 className="font-semibold">共享到智能体</h3>
            <select
              className={field}
              aria-label="目标智能体"
              value={agentId}
              onChange={(e) => {
                setAgent(e.target.value);
                setAuto(false);
                setTicket("");
              }}
            >
              <option value="">选择目标智能体</option>
              {data.agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} · {a.everyone ? "应用全员" : "指定成员"}
                </option>
              ))}
            </select>
            <label className="flex gap-2">
              <input
                type="checkbox"
                checked={auto}
                disabled={!agent?.auto}
                onChange={(e) => {
                  setAuto(e.target.checked);
                  setTicket("");
                }}
              />
              申请自动调度
            </label>
            <p className="text-muted-foreground text-xs">
              默认手选。已通过本次修订的本人试跑及回归后，提交独立审核。
            </p>
            <Button
              disabled={
                busy ||
                !clean ||
                !agent ||
                !passed ||
                !!conflicts.length ||
                !body.cases.length
              }
              onClick={() => void apply()}
            >
              提交审核
            </Button>
          </section>
          {record && (
            <section className={panel}>
              <h3 className="font-semibold">修订差异</h3>
              <select
                aria-label="查看修订"
                value={history?.revision ?? ""}
                className={field}
                onChange={(e) => {
                  const v = e.target.value;
                  if (v)
                    void run(async () =>
                      setHistory(
                        await api<Version>(`${root}/drafts/${record.id}/${v}`),
                      ),
                    );
                }}
              >
                <option value="">选择修订</option>
                {Array.from(
                  { length: record.revision },
                  (_, i) => record.revision - i,
                ).map((v) => (
                  <option key={v} value={v}>
                    修订 {v}
                  </option>
                ))}
              </select>
              {history && (
                <BlueprintDiff diff={history.diff} assets={data.assets} />
              )}
              {history && (
                <Button
                  variant="outline"
                  onClick={() => {
                    change(history.body);
                  }}
                >
                  作为新修订编辑
                </Button>
              )}
            </section>
          )}
        </div>
      </div>
    </fieldset>
  );
}
