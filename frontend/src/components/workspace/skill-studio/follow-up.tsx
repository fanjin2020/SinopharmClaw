import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";

import { api, type Trial } from "./api";
import { field } from "./fields";
import { AvailabilityNotice, type Availability } from "./trial-availability";

type Proposal = {
  state?: "cancelled" | "clarify" | "period" | "confirm";
  kind?: "period" | "organization" | "year_reference" | "conditions";
  reason?: string;
  unresolved?: string;
  term?: string;
  alternatives?: { label: string; replacement: string }[];
  choices?: string[];
  more?: boolean;
  title: string;
  month: string;
  previous: string;
  previous_end_month?: string;
  end_month?: string;
  comparison?: Trial["comparison"];
  availability?: Availability;
  last_closed?: string;
  companies: string[];
  proof: string;
  expires_seconds?: number;
  command?: string;
  options?: { name: string; code: string }[];
};
type Pending = {
  proposal: Proposal;
  deadline?: number;
  finish: (value: string | null) => void;
};

function deadline(proposal: Proposal, start: number) {
  // 从请求开始计时，网络延迟不会延长服务端签发的有效期。
  return proposal.proof && proposal.expires_seconds !== undefined
    ? start + proposal.expires_seconds * 1000
    : undefined;
}

export function useStudioFollowUp(thread: string, reference: string) {
  const [pending, setPending] = useState<Pending>();
  const [expiredAt, setExpiredAt] = useState<number>();
  const expiresAt = pending?.deadline;
  const expired = expiresAt !== undefined && expiredAt === expiresAt;
  useEffect(() => {
    if (expiresAt === undefined) return;
    const timer = window.setTimeout(
      () => setExpiredAt(expiresAt),
      Math.max(0, expiresAt - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [expiresAt]);
  const [reviewText, setReviewText] = useState("");
  const [rechecking, setRechecking] = useState(false);
  const [clarifyMonth, setClarifyMonth] = useState("");
  const original = useRef("");
  const [month, setMonth] = useState("");
  const [codes, setCodes] = useState("");
  const [comparison, setComparison] =
    useState<NonNullable<Trial["comparison"]>>("");
  const [end, setEnd] = useState("");
  const active = useRef<Pending | null>(null);
  const generation = useRef<AbortController | null>(null);
  useEffect(() => {
    const current = new AbortController();
    generation.current = current;
    return () => {
      current.abort();
      active.current?.finish(null);
      active.current = null;
    };
  }, [thread, reference]);
  const check = useCallback(
    async (text: string): Promise<string | null> => {
      // 仅对单独点选的技能和短追问弹出条件卡。附件和普通聊天不重复发送。
      const initial =
        text.length <= 180 &&
        /^\/studio-(?!confirm(?: |$))[\w-]{1,64}(?: |$)/.test(text.trim());
      const compact = text
        .trim()
        .replace(/(\d)\s*年\s*/gu, "$1年")
        .replace(/(\d)\s+月/gu, "$1月");
      // 前端只识别追问入口，原句（包括未识别的后半句）交给网关完整核对。
      const change =
        /^(?:改成|改为|改到|换成|换到|只看|仅看)\s*\S/u.test(compact) ||
        /^(?:那|再看|再查|看看|加上|增加)?\s*(?:同比|环比|取消比较|不比较|(?:与|和|跟|对比)?(?:去年|上年)同期(?:对比|比较|比)?|上一个统计月|上个?月|下一个统计月|下个?月|本月|这个月|同月|(?:19|20)\d{2}(?:年|-)?(?:[\d一二三四五六七八九十]{1,2}月?|第?[一二三四1-4]季度|[上下]半年)|[\d一二三四五六七八九十]{1,2}月)(?=$|[，,；;、\s？?。！!至到~—-]|呢|怎么样|再来一次|同比|环比|只看|仅看|按|限|不含|排除|公司[=＝])/u.test(
          compact,
        ) ||
        /^(?:那|再看|再查|看看)?\s*(?:公司[=＝]|(?!\/)[^\s，,、；;]{1,80}公司(?=[，,、；;\s]|同比|环比))/u.test(
          compact,
        );
      const cancel =
        /^(?:请|帮我)?取消(?:刚才|上次|上一份|刚刚|这份|那份|查询|执行)/u.test(
          compact,
        );
      if (!initial && (!thread || text.length > 180 || (!change && !cancel)))
        return text;
      const id = generation.current;
      const start = Date.now();
      try {
        const proposal = await api<Proposal | null>(
          initial ? "/conditions" : "/follow-up",
          {
            thread,
            text,
            reference,
            ...(cancel ? { clear: true } : {}),
          },
        );
        if (!id || id.signal.aborted || generation.current !== id) return null;
        if (!proposal) return text;
        if (active.current || proposal.state === "cancelled") return null;
        original.current = text;
        setReviewText(
          initial ? text.trim().replace(/^\S+\s*/, "") : text.trim(),
        );
        setClarifyMonth("");
        setMonth(proposal.month);
        setEnd(proposal.end_month ?? "");
        setComparison(proposal.comparison ?? "");
        setCodes(proposal.companies.join("、"));
        return await new Promise<string | null>((resolve) => {
          const item = {
            proposal,
            deadline: deadline(proposal, start),
            finish: (value: string | null) => {
              setPending(undefined);
              active.current = null;
              resolve(value);
            },
          };
          active.current = item;
          setPending(item);
        });
      } catch (e) {
        toast.error(
          e instanceof Error ? e.message : "未能确认上次执行范围，请重新指定。",
        );
        return null;
      }
    },
    [thread, reference],
  );
  const values = [...new Set(codes.split(/[\s,，、]+/).filter(Boolean))];
  const invalid =
    values.length > 1500 ||
    values.some((v) => !/^[\p{L}\p{N}_.-]{1,64}$/u.test(v));
  const edited =
    pending &&
    (pending.proposal.month !== month ||
      (pending.proposal.end_month ?? "") !== end ||
      (pending.proposal.comparison ?? "") !== comparison ||
      pending.proposal.companies.join("、") !== values.join("、"));
  const changed = edited && !pending.proposal.command;
  async function review() {
    if (!pending || rechecking) return;
    const command = pending.proposal.command;
    const clarifying = pending.proposal.state === "clarify";
    const text = command
      ? command + " " + reviewText.trim()
      : clarifying
        ? reviewText.trim()
        : original.current;
    setRechecking(true);
    const start = Date.now();
    try {
      const updated = await api<Proposal | null>(
        command ? "/conditions" : "/follow-up",
        {
          text,
          thread,
          reference,
          ...(!command && !clarifying
            ? {
                adjusted: {
                  month,
                  end_month: end || null,
                  comparison,
                  companies: values,
                },
              }
            : {}),
        },
      );
      if (active.current !== pending) return;
      if (!updated && clarifying) {
        toast.error("请确认填写了一个可识别的公司编码或统计期间。");
        return;
      }
      if (!updated || updated.state === "cancelled") {
        pending.finish(null);
        return;
      }
      const next = {
        ...pending,
        proposal: updated,
        deadline: deadline(updated, start),
      };
      active.current = next;
      setPending(next);
      if (!command && updated.state === "confirm") original.current = text;
      setMonth(updated.month);
      setEnd(updated.end_month ?? "");
      setComparison(updated.comparison ?? "");
      setCodes(updated.companies.join("、"));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "未通过核验，请重新选择。");
    } finally {
      setRechecking(false);
    }
  }
  const dialog = pending && (
    <Dialog
      open
      onOpenChange={(v) => {
        if (!v) pending.finish(null);
      }}
    >
      <DialogContent className="max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>确认执行「{pending.proposal.title}」</DialogTitle>
          <DialogDescription>
            {pending.proposal.command ? (
              "请选择统计期间和已授权的组织，确认后才取数。"
            ) : (
              <>
                上次统计期间为 {pending.proposal.previous}
                {pending.proposal.previous_end_month &&
                  " 至 " + pending.proposal.previous_end_month}
                。“上个月”按上次起始月向前推一个月。请确认本次范围。
              </>
            )}
          </DialogDescription>
        </DialogHeader>
        {pending.proposal.state === "clarify" ? (
          <>
            <p role="status">{pending.proposal.reason}</p>
            {pending.proposal.unresolved && (
              <blockquote className="border-l-2 pl-3 text-sm break-words">
                {pending.proposal.unresolved}
              </blockquote>
            )}
            {pending.proposal.kind === "period" && (
              <div className="flex flex-wrap items-end gap-2">
                <label>
                  补充统计月份
                  <input
                    type="month"
                    className={field}
                    value={clarifyMonth}
                    disabled={rechecking}
                    onChange={(e) => setClarifyMonth(e.target.value)}
                  />
                </label>
                <Button
                  variant="outline"
                  disabled={!clarifyMonth || rechecking}
                  onClick={() => {
                    const term = pending.proposal.term;
                    setReviewText(
                      term && reviewText.includes(term)
                        ? reviewText.replace(term, clarifyMonth)
                        : reviewText.trim() + " " + clarifyMonth,
                    );
                  }}
                >
                  加入月份
                </Button>
                {pending.proposal.last_closed && (
                  <Button
                    variant="outline"
                    disabled={rechecking}
                    onClick={() =>
                      setReviewText(reviewText.trim() + " 最近结账月")
                    }
                  >
                    最近结账月 · {pending.proposal.last_closed}
                  </Button>
                )}
              </div>
            )}
            {pending.proposal.term &&
              reviewText.includes(pending.proposal.term) && (
                <div className="flex flex-wrap gap-2">
                  {/* 两种含义仅替换歧义短语，必须连同公司和其余限制重新核对。 */}
                  {pending.proposal.alternatives?.map((option) => (
                    <Button
                      key={option.replacement}
                      variant="outline"
                      disabled={rechecking}
                      className="h-auto whitespace-normal"
                      onClick={() =>
                        setReviewText(
                          reviewText.replace(
                            pending.proposal.term ?? "",
                            () => option.replacement,
                          ),
                        )
                      }
                    >
                      {option.label}
                    </Button>
                  ))}
                  {pending.proposal.choices?.map((code) => (
                    <Button
                      key={code}
                      variant="outline"
                      disabled={rechecking}
                      onClick={() =>
                        setReviewText(
                          reviewText.replace(
                            pending.proposal.term ?? "",
                            " 公司=" + code + " ",
                          ),
                        )
                      }
                    >
                      {pending.proposal.term} · {code}
                    </Button>
                  ))}
                  {pending.proposal.more && (
                    <span>还有同名组织，请在原句中指定公司编码。</span>
                  )}
                </div>
              )}
            <label>
              补充原查询的月份、公司编码或限定条件
              <textarea
                className={field}
                value={reviewText}
                disabled={rechecking}
                onChange={(e) => setReviewText(e.target.value)}
                maxLength={
                  180 -
                  (pending.proposal.command
                    ? pending.proposal.command.length + 1
                    : 0)
                }
              />
            </label>
            <p className="text-muted-foreground text-sm">
              请保留原有条件。若技能不支持所需筛选，请取消并联系管理员确认口径。
            </p>
            <div className="flex gap-2">
              <Button variant="ghost" onClick={() => pending.finish(null)}>
                取消
              </Button>
              <Button
                disabled={
                  rechecking ||
                  !reviewText.trim() ||
                  reviewText.trim().length +
                    (pending.proposal.command?.length ?? 0) +
                    (pending.proposal.command ? 1 : 0) >
                    180
                }
                onClick={() => void review()}
              >
                重新核对条件
              </Button>
            </div>
          </>
        ) : (
          <>
            <label>
              统计月份
              <input
                type="month"
                value={month}
                disabled={rechecking}
                className={field}
                onChange={(e) => setMonth(e.target.value)}
              />
            </label>
            <label>
              结束月份（可空）
              <input
                type="month"
                value={end}
                disabled={rechecking}
                min={month}
                onChange={(e) => setEnd(e.target.value)}
                className={field}
              />
            </label>
            <label>
              比较方式
              <select
                className={field}
                value={comparison}
                disabled={rechecking}
                onChange={(e) =>
                  setComparison(e.target.value as typeof comparison)
                }
              >
                <option value="">不比较</option>
                <option>同比</option>
                <option>环比</option>
              </select>
            </label>
            {pending.proposal.options && (
              <select
                aria-label="添加授权公司"
                className={field}
                disabled={rechecking}
                value=""
                onChange={(e) =>
                  setCodes([...values, e.target.value].join("、"))
                }
              >
                <option value="" disabled>
                  选择已授权的公司
                </option>
                {pending.proposal.options.map((o) => (
                  <option key={o.code} value={o.code}>
                    {o.name} · {o.code}
                  </option>
                ))}
              </select>
            )}
            <label>
              公司编码（用顿号分隔，最多 1500 家）
              <input
                value={codes}
                className={field}
                disabled={rechecking}
                onChange={(e) => setCodes(e.target.value)}
              />
            </label>
            <div className="flex max-h-24 flex-wrap gap-2 overflow-y-auto">
              {values.length ? (
                values.map((v) => (
                  <span
                    className="bg-muted rounded-md px-2 py-1 text-sm"
                    key={v}
                  >
                    {v}
                  </span>
                ))
              ) : (
                <span>将使用本人全部已授权范围</span>
              )}
            </div>
            {(invalid || codes.length + values.length * 3 > 2700) && (
              <p role="alert">请核对编码格式，长名单请在工坊执行。</p>
            )}
            {!edited && !expired && pending.proposal.availability && (
              <AvailabilityNotice
                result={pending.proposal.availability}
                trial={{ month, end_month: end || undefined, comparison }}
                busy={rechecking}
                onSelect={(start, last) => {
                  setMonth(start);
                  setEnd(last);
                }}
              />
            )}
            {expired && (
              <p role="status">确认号已过期，已保留编辑值。请重新核对范围。</p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button variant="ghost" onClick={() => pending.finish(null)}>
                取消
              </Button>
              {!pending.proposal.command && (
                <Button
                  variant="outline"
                  onClick={async () => {
                    try {
                      await api("/follow-up", {
                        thread,
                        reference,
                        text: "",
                        clear: true,
                      });
                      pending.finish(null);
                      toast.success("已清空追问条件");
                    } catch {
                      toast.error("清空失败，请重试");
                    }
                  }}
                >
                  清空条件
                </Button>
              )}
              <Button
                disabled={
                  rechecking ||
                  (!pending.proposal.command && !pending.proposal.proof) ||
                  !month ||
                  invalid ||
                  (!!end && end < month) ||
                  codes.length + values.length * 3 > 2700
                }
                onClick={() =>
                  changed ||
                  expired ||
                  (pending.deadline !== undefined &&
                    Date.now() >= pending.deadline)
                    ? void review()
                    : pending.finish(
                        [
                          pending.proposal.command ??
                            "/studio-confirm " + pending.proposal.proof,
                          month + (end ? "至" + end : "") + comparison,
                          ...values.map((c) => "公司=" + c),
                        ].join(" "),
                      )
                }
              >
                {changed || expired ? "重新核对范围" : "确认执行"}
              </Button>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
  return { check, dialog };
}
