import { useId, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { GatewayApiError } from "@/core/api/errors";

import {
  api,
  type Blueprint,
  type BlueprintDifference,
  type Context,
  type Draft,
  type InterviewCandidate,
  type InterviewResponse,
} from "./api";
import { BlueprintDiff } from "./blueprint-diff";
import { field, panel } from "./fields";
import {
  applyFields,
  type AuthoringState,
  available,
  canUseProposal,
  type Change,
  changedFields,
  initiallySelected,
  labels,
} from "./interview-edits";
import { MetricRequest } from "./metric-request";

const reasons: Record<string, string> = {
  MODEL_DISABLED: "当前未启用模型辅助。",
  MODEL_OUT_OF_SCOPE: "当前应用或账号未启用模型辅助。",
  MODEL_TIMEOUT: "模型暂不可用，已按目录匹配。本次请求超时。",
  MODEL_UNAVAILABLE: "模型暂不可用，已按目录匹配。",
  MODEL_INVALID: "模型返回的建议格式有误，已按目录匹配。",
  MODEL_REJECTED: "模型建议未通过核验，请检查指标和版本。",
  NO_CANDIDATES: "当前目录里没有匹配的可用指标。",
  LOCAL_EXACT: "已按目录核对选定口径。",
};

type Turn = {
  basis: object;
  reply: InterviewResponse;
  selections: InterviewCandidate[];
  accepted: Change[];
};
type Applied = {
  before: AuthoringState;
  after: AuthoringState;
  turn: Turn;
  message: string;
  data: Context["data"];
};

export function InterviewPanel({
  context,
  initialRequest,
  record,
  value,
  normalized,
  ready,
  invalidLimit,
  onApply,
}: {
  context: Context;
  initialRequest?: string;
  record?: Draft;
  value: AuthoringState;
  normalized: Blueprint;
  ready: boolean;
  invalidLimit: boolean;
  onApply: (value: AuthoringState, message: string) => void;
}) {
  const { root, data, busy, run } = context;
  const [ask, setAsk] = useState(initialRequest ?? "");
  const [scope, setScope] = useState<"draft" | "trial">("draft");
  const [answer, setAnswer] = useState<Turn>();
  const [last, setLast] = useState<Applied>();
  const scopeGroup = useId();
  const sequence = useRef(0);
  // 手填、试跑对比、保存修订和刷新目录都会换一份上下文。旧回包不参与渲染或采纳。
  const basis = useMemo(
    () => ({ root, data, value, record }),
    [root, data, value, record],
  );
  const turn = answer?.basis === basis ? answer : undefined;
  const undo = last?.after === value && last.data === data ? last : undefined;
  const latest = data.drafts.find((item) => item.id === record?.id);
  const outdated = !!latest && latest.revision !== record?.revision;
  const trial = scope === "trial";
  const canAsk =
    !busy &&
    !outdated &&
    !invalidLimit &&
    !!ask.trim() &&
    ask.length <= 1000 &&
    (!trial || ready);

  function invalidate() {
    sequence.current++;
    setAnswer(undefined);
  }
  function edit(text: string) {
    invalidate();
    setAsk(text);
  }
  function interview(selections: InterviewCandidate[] = []) {
    if (!canAsk) return;
    invalidate();
    const id = sequence.current;
    void run(async () => {
      let reply: InterviewResponse;
      try {
        reply = await api<InterviewResponse>(`${root}/interview`, {
          message: ask,
          ...(ready ? { current: normalized } : { editing: normalized }),
          ...(record && { draft_id: record.id, revision: record.revision }),
          ...(trial && { scope, comparison: value.comparison }),
          ...(value.manual.length && { manual_fields: value.manual }),
          ...(selections.length && {
            selections: selections.map(({ id, version }) => ({
              asset_id: id,
              version,
            })),
          }),
        });
      } catch (error) {
        reply =
          error instanceof GatewayApiError && error.status === 409
            ? {
                message:
                  "草稿已有更新，请保留手写内容并从草稿列表打开最新修订。",
              }
            : {
                message:
                  "暂时无法核对建议，已保留需求和草稿。请重试或继续手动编辑。",
                retryable: true,
              };
      }
      if (id !== sequence.current) return;
      if (
        (reply.revision != null &&
          reply.revision !== (record?.revision ?? 0)) ||
        (reply.scope && reply.scope !== scope)
      ) {
        reply = { message: "修订或修改范围已变化，请重新核对后生成候选。" };
      }
      const accepted = changedFields(reply, value, scope).filter((key) =>
        initiallySelected(key, value, reply.proposal),
      );
      setAnswer({ basis, reply, selections, accepted });
    });
  }
  function accept(current: Turn) {
    if (
      busy ||
      outdated ||
      current !== turn ||
      !current.accepted.length ||
      !canUseProposal(
        current.reply,
        data.assets,
        value.body,
        current.selections,
      )
    )
      return;
    const after = applyFields(value, current.reply, current.accepted);
    setLast({ before: value, after, turn: current, message: ask, data });
    // 允许先采纳已确认的部分，不让尚未匹配的原始诉求随之消失。
    edit(current.reply.unmet?.length ? ask : "");
    onApply(
      after,
      after.body === value.body
        ? "已更新本次试跑对比，草稿保持原样。"
        : "已采纳勾选项，可继续描述下一处修改。",
    );
  }
  function revert(key?: Change) {
    if (!undo || busy || outdated) return;
    invalidate();
    const accepted = undo.turn.accepted.filter((item) => key && item !== key);
    const after = applyFields(undo.before, undo.turn.reply, accepted);
    setLast(
      accepted.length
        ? { ...undo, after, turn: { ...undo.turn, accepted } }
        : undefined,
    );
    if (!accepted.length && !ask) setAsk(undo.message);
    onApply(
      after,
      key ? "已撤销" + labels[key] + "的修改。" : "已撤销上次采纳。",
    );
  }
  const reply = turn?.reply;
  const fields = reply ? changedFields(reply, value, scope) : [];
  // 网关会为旧版界面把降级说明加在消息开头；新版已在来源中解释，澄清问题只展示一次。
  const message =
    reply?.source && reply.retryable
      ? reply.message.replace(/^模型暂不可用，已按目录匹配。/, "")
      : reply?.message;
  return (
    <section className={panel + " text-sm"}>
      <h3 className="font-semibold">描述你要做的报告</h3>
      {undo && !outdated && (
        <div className="bg-muted/50 space-y-2 rounded-lg p-3">
          <p className="break-words">上轮需求 · {undo.message}</p>
          <p>已采纳{undo.turn.accepted.map((k) => labels[k]).join("、")}</p>
          {undo.turn.reply.unmet?.map((line) => (
            <p key={line}>仍需补充 · {line}</p>
          ))}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => revert()}>
              撤销上次采纳
            </Button>
            {undo.turn.accepted.length > 1 && (
              <details>
                <summary className="cursor-pointer py-1.5">逐项撤销</summary>
                {undo.turn.accepted.map((k) => (
                  <Button
                    size="sm"
                    variant="ghost"
                    key={k}
                    onClick={() => revert(k)}
                  >
                    撤销{labels[k]}
                  </Button>
                ))}
              </details>
            )}
          </div>
        </div>
      )}
      <fieldset className="flex flex-wrap gap-x-4 gap-y-1">
        <legend className="sr-only">本轮修改范围</legend>
        {(["draft", "trial"] as const).map((item) => (
          <label key={item} className="flex items-center gap-2">
            <input
              type="radio"
              name={scopeGroup}
              checked={item === scope}
              onChange={() => {
                invalidate();
                setScope(item);
              }}
            />
            {item === "draft" ? "修改草稿" : "仅本次试跑"}
          </label>
        ))}
      </fieldset>
      {trial && (
        <p className="text-muted-foreground">
          {ready
            ? "仅调整试跑的比较方式。月份和公司可在试跑区选择。"
            : "请先填写技能名称、业务任务，并选择至少一个指标。"}
        </p>
      )}
      <textarea
        className={field}
        aria-label="访谈需求"
        value={ask}
        maxLength={1000}
        onChange={(e) => edit(e.target.value)}
        placeholder={
          trial
            ? "例如，改成环比"
            : ready
              ? "例如，不要排名，改成环比"
              : "例如，按公司看月末人数，用柱状图展示"
        }
      />
      {ask.length > 1000 && (
        <p role="alert">需求过长，请精简到 1000 字以内。</p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          disabled={!canAsk}
          onClick={() => interview(turn?.selections)}
        >
          生成候选卡片
        </Button>
        {!trial && (
          <details>
            <summary className="cursor-pointer">补充要求</summary>
            {["按公司柱状图对比", "折线趋势图并做同比", "按公司排名前 5"].map(
              (phrase) => (
                <Button
                  key={phrase}
                  size="sm"
                  variant="ghost"
                  disabled={ask.trim().length + phrase.length + 1 > 1000}
                  onClick={() =>
                    edit(ask.trim() ? ask.trim() + "，" + phrase : phrase)
                  }
                >
                  + {phrase}
                </Button>
              ),
            )}
          </details>
        )}
      </div>
      {outdated && (
        <p role="alert">
          已有更新的草稿修订。请先保留手写内容，再从草稿列表打开最新修订。
        </p>
      )}
      {!outdated && turn && reply && (
        <div
          aria-live="polite"
          className="space-y-3 rounded-lg border p-3 break-words"
        >
          {reply.source && (
            <p className="text-muted-foreground">
              {reply.source === "model" ? "模型建议" : "本地匹配"}
              {reply.reason &&
                reasons[reply.reason] &&
                " · " + reasons[reply.reason]}
            </p>
          )}
          {message && <p>{message}</p>}
          {reply.retryable && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => interview(turn.selections)}
            >
              {reply.source ? "重试模型建议" : "重新核对"}
            </Button>
          )}
          {turn.selections.map((item) => (
            <p key={item.id}>
              本轮已选 {item.name} · V{item.version}{" "}
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  interview(turn.selections.filter((c) => c.id !== item.id))
                }
              >
                取消选择
              </Button>
            </p>
          ))}
          {reply.candidates?.map((item) => {
            const asset = available(data.assets, item.id, item.version);
            const through =
              item.closed_through === undefined
                ? asset?.closed_through
                : item.closed_through;
            return (
              <article
                key={item.id + "/" + item.version}
                className="space-y-1 rounded-md border p-3"
              >
                <b>
                  {item.name} · V{item.version}
                </b>
                <p>
                  {item.meaning || (asset?.meaning ?? "") || "暂无口径说明"}
                </p>
                <p className="text-muted-foreground">
                  {item.unit || "单位未标注"} ·{" "}
                  {(item.groups ?? asset?.groups ?? []).join(" / ") || "仅汇总"}{" "}
                  · {through ? "已关账至 " + through : "关账状态未知"}
                </p>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!asset}
                  onClick={() =>
                    interview([
                      ...turn.selections.filter((c) => c.id !== item.id),
                      item,
                    ])
                  }
                >
                  {asset
                    ? "选择" + item.name + " V" + item.version
                    : "此版本已不可用"}
                </Button>
              </article>
            );
          })}
          {reply.unmet
            ?.filter((line) => line !== message)
            .map((line) => (
              <p key={line}>尚未满足 · {line}</p>
            ))}
          {reply.conflicts?.map((line) => (
            <p key={line}>请手动核对 · {line}</p>
          ))}
          {!!reply.checks?.length && (
            <details>
              <summary className="cursor-pointer">
                试跑前需核对 {reply.checks.length} 项
              </summary>
              <ul className="list-inside list-disc">
                {reply.checks.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </details>
          )}
          {!!fields.length &&
            (canUseProposal(reply, data.assets, value.body, turn.selections) ? (
              <>
                <p>勾选要采纳的修改。未勾选的内容保持原样。</p>
                {fields.map((key) => {
                  const checked = turn.accepted.includes(key);
                  return (
                    <div key={key} className="space-y-2 border-t pt-2">
                      <label className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() =>
                            setAnswer({
                              ...turn,
                              accepted: checked
                                ? turn.accepted.filter((k) => k !== key)
                                : [...turn.accepted, key],
                            })
                          }
                        />
                        采纳{labels[key]}
                      </label>
                      {key === "comparison" ? (
                        <>
                          <p className="text-muted-foreground">
                            当前试跑 · {value.comparison || "不比较"}
                          </p>
                          <p>
                            试跑对比 · {(reply.comparison ?? "") || "不比较"}
                          </p>
                        </>
                      ) : (
                        reply.proposal && (
                          <BlueprintDiff
                            assets={data.assets}
                            diff={[
                              {
                                field: key,
                                before: value.body[key],
                                after: reply.proposal[key],
                              } as BlueprintDifference,
                            ]}
                          />
                        )
                      )}
                    </div>
                  );
                })}
                <Button
                  size="sm"
                  disabled={!turn.accepted.length || busy}
                  onClick={() => accept(turn)}
                >
                  {trial
                    ? "仅应用到本次试跑"
                    : reply.unmet?.length
                      ? "仅采纳已匹配项"
                      : "采用候选"}
                </Button>
              </>
            ) : (
              <p role="alert">
                候选与已选版本或当前目录不一致。请重新核对口径。
              </p>
            ))}
        </div>
      )}
      {data.assets.length > 0 &&
        !outdated &&
        (reply?.can_request_metric === true ||
          undo?.turn.reply.can_request_metric === true) && <MetricRequest />}
    </section>
  );
}
