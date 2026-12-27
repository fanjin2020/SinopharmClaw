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
  type Trial,
} from "./api";
import { BlueprintDiff, describeCase, describeStep } from "./blueprint-diff";
import { field, month, panel, split } from "./fields";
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
type InterviewResponse = {
  message: string;
  changes?: string[];
  checks?: string[];
  proposal?: Blueprint;
  comparison?: NonNullable<Trial["comparison"]> | null;
  candidates?: {
    id: string;
    version: number;
    name: string;
    meaning: string;
    unit: string;
  }[];
};

export function Builder({
  context,
  initial,
  onClose,
}: {
  context: Context;
  initial?: Draft;
  onClose: () => void;
}) {
  const { data, root, run, busy, reload } = context;
  const [record, setRecord] = useState(initial);
  const [body, setBody] = useState(initial?.body ?? blank);
  const [ask, setAsk] = useState("");
  const [answer, setAnswer] = useState<InterviewResponse>();
  const [comparison, setComparison] =
    useState<NonNullable<Trial["comparison"]>>("");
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
  function change(patch: Partial<Blueprint>) {
    setBody({ ...body, ...patch });
    setAnswer(undefined);
    setPassed(false);
    setNotice("");
    setTicket("");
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
  const ready =
    body.steps.length > 0 &&
    body.title.trim() &&
    body.purpose.trim().length >= 2;
  const normalized = {
    ...body,
    rules: split(body.rules.join("\n")),
    questions: split(body.questions.join("\n")),
  };
  async function persist(month?: string) {
    if (clean && (!month || body.cases.length)) return record;
    const saved = await api<Draft>(`${root}/drafts`, {
      body:
        month && !body.cases.length
          ? { ...normalized, cases: [{ month, expected: "available" }] }
          : normalized,
      draft_id: record?.id,
      revision: record?.revision ?? 0,
    });
    setRecord(saved);
    setBody(saved.body);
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
      if (!record || !agent) return;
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
  const interview = () =>
    run(async () => {
      const suggestion = await api<InterviewResponse>(`${root}/interview`, {
        message: ask,
        current: ready ? normalized : undefined,
      });
      setAnswer(suggestion);
    });
  function acceptSuggestion() {
    if (!answer?.proposal) return;
    if (!answer.changes || answer.changes.some((item) => item !== "试跑对比")) {
      change(answer.proposal);
    }
    if (answer.comparison !== null && answer.comparison !== undefined) {
      setComparison(answer.comparison);
      setPassed(false);
    }
    setAnswer(undefined);
    setAsk("");
    setNotice("已采纳候选，可继续描述下一处修改。");
  }
  return (
    <fieldset disabled={busy} className="min-w-0 space-y-4">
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
            done: passed && clean,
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
            placeholder="搜索名称或含义"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {data.assets.length === 0 && (
            <p className="text-muted-foreground text-sm">
              没有可用指标，请检查角色和资产发布状态。
            </p>
          )}
          <div className="max-h-[60vh] space-y-3 overflow-y-auto">
            {data.assets
              .filter((a) => (a.name + a.meaning).includes(query))
              .map((a) => (
                <article
                  key={a.id + a.version}
                  className="space-y-2 rounded-lg border p-3 text-sm"
                >
                  <div className="flex items-center justify-between">
                    <b>{a.name}</b>
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={"添加" + a.name}
                      disabled={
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
                    V{a.version} · {a.unit} · {a.groups.join(" / ") || "仅汇总"}
                  </p>
                </article>
              ))}
          </div>
        </section>
        <div className="min-w-0 space-y-4">
          <section className={panel}>
            <h3 className="font-semibold">描述你要做的报告</h3>
            <textarea
              className={field}
              aria-label="访谈需求"
              value={ask}
              maxLength={1000}
              onChange={(e) => setAsk(e.target.value)}
              placeholder={
                ready
                  ? "例如，把当前草稿改成趋势图，再做同比。"
                  : "例如，按公司看月末人数，用柱状图展示。"
              }
            />
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                disabled={busy || ask.trim().length === 0}
                onClick={() => void interview()}
              >
                生成候选卡片
              </Button>
              {["按公司柱状图对比", "折线趋势图并做同比", "按公司排名前 5"].map(
                (phrase) => (
                  <Button
                    key={phrase}
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="text-xs"
                    disabled={busy}
                    onClick={() =>
                      setAsk((prev) =>
                        prev.trim() ? prev.trim() + "，" + phrase : phrase,
                      )
                    }
                  >
                    + {phrase}
                  </Button>
                ),
              )}
            </div>
            {answer && (
              <div className="space-y-2 rounded-lg bg-teal-600/5 p-3 text-sm">
                <p>{answer.message}</p>
                {!!answer.candidates?.length && (
                  <div className="space-y-1">
                    <p className="text-muted-foreground text-xs">
                      点击下方相近指标即可快速填入需求：
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {answer.candidates.map((cand) => (
                        <Button
                          key={cand.id + cand.version}
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() =>
                            setAsk((prev) =>
                              prev.includes(cand.name)
                                ? prev
                                : cand.name + (prev ? "，" + prev : ""),
                            )
                          }
                        >
                          + {cand.name}
                          {cand.unit ? `（${cand.unit}）` : ""}
                        </Button>
                      ))}
                    </div>
                  </div>
                )}
                {answer.checks?.map((c) => (
                  <p className="text-muted-foreground" key={c}>
                    {c}
                  </p>
                ))}
                {answer.proposal && (
                  <>
                    <b>{answer.proposal.title}</b>
                    {answer.proposal.steps.map((s) => (
                      <p key={s.asset_id}>{describeStep(s, data.assets)}</p>
                    ))}
                    {answer.comparison != null && (
                      <p>试跑对比 · {answer.comparison || "不比较"}</p>
                    )}
                    <Button size="sm" onClick={acceptSuggestion}>
                      采用候选
                    </Button>
                  </>
                )}
              </div>
            )}
          </section>
          <section className={panel + " text-sm"}>
            <h3 className="font-semibold">技能与规则</h3>
            <label className="block space-y-1">
              技能名称
              <input
                maxLength={80}
                className={field}
                value={body.title}
                onChange={(e) => change({ title: e.target.value })}
              />
            </label>
            <label className="block space-y-1">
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
                              value={s.limit ?? 10}
                              onChange={(e) =>
                                step(i, { limit: Number(e.target.value) })
                              }
                            />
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
              <label key={k} className="block space-y-1">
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
              <fieldset className="space-y-1">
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
          <section className={panel}>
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
            <Button
              variant="outline"
              size="sm"
              disabled={body.cases.length >= 5}
              onClick={() =>
                change({
                  cases: [
                    ...body.cases,
                    { month: month(), expected: "available" },
                  ],
                })
              }
            >
              添加案例
            </Button>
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
              comparisonControl={{ value: comparison, onChange: setComparison }}
            />
          </section>
          <section className={panel + " text-sm"}>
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
              disabled={busy || !clean || !agent || !passed}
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
