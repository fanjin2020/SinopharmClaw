import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  scrollToLineageTarget,
  withAdminScope,
} from "@/core/organization/admin-links";

import { firstPage, Pager, ReviewFilter } from "../review-paging";

import { api, type Context, type Review, type Workspace } from "./api";
import { field, panel } from "./fields";

const states: Record<string, string> = {
  approved: "待发布",
  pending: "待审核",
  published: "历史版本",
  rejected: "已驳回",
};
const operations: Record<string, string> = {
  approve: "审核通过",
  reject: "驳回",
  publish: "发布",
  disable: "退役并保留历史",
  revoke: "安全撤销",
  rollback: "回滚到此版本",
  save: "保存",
  test: "试跑",
  submit: "申请",
  execute: "执行",
  grant: "调整角色",
  register: "登记资产",
  download: "导出",
  reference: "制度变更",
  enable: "启用",
};

function Card({
  context,
  item,
  canOpenRouting,
}: {
  context: Context;
  item: Review;
  canOpenRouting: boolean;
}) {
  const { root, data, run, reload, busy } = context;
  const [reason, setReason] = useState("");
  const canReview = data.actions.includes("review") && !item.own;
  const canPublish = data.actions.includes("publish");
  const [notice, setNotice] = useState("");
  const [published, setPublished] = useState(false);
  const buttons: string[] = [];
  if (item.status === "pending" && canReview) buttons.push("approve", "reject");
  if (canPublish && !item.revoked) {
    if (item.live) buttons.push("disable", "revoke");
    else if (
      !item.own &&
      item.status === "approved" &&
      !item.separate_publisher_needed
    )
      buttons.push("publish");
    else if (!item.own && item.status === "published") buttons.push("rollback");
    if (!item.live && item.current_binding) buttons.push("revoke");
  }
  const act = (action: string) =>
    run(async () => {
      const r = await api<{ conflicts: number }>(
        `${root}/reviews/${encodeURIComponent(item.id)}`,
        {
          action,
          reason,
          epoch: item.epoch,
        },
      );
      setReason("");
      setNotice(
        r.conflicts
          ? "有 " + r.conflicts + " 条重复问法，已跳过。"
          : "操作已记录。",
      );
      await reload();
      setPublished(action === "publish");
    });
  return (
    <article
      className={panel}
      id={"lineage-review-" + item.id}
      ref={scrollToLineageTarget}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <b>
          {item.body.title} · V{item.revision}
        </b>
        <span className="text-teal-700 dark:text-teal-300">
          {item.revoked
            ? "已撤销"
            : item.live
              ? "已绑定"
              : item.current_binding
                ? "已退役"
                : states[item.status]}
        </span>
      </div>
      <p>{item.body.purpose}</p>
      <p className="text-muted-foreground">
        {item.target ?? "目标已失效"} ·{" "}
        {item.everyone ? "应用全员" : "指定成员"} ·{" "}
        {item.automatic ? "自动调度和手选" : "仅手选"}
        {item.own ? " · 我的申请" : ""}
      </p>
      <p className="text-xs">
        {item.compared
          ? "申请时已核对 " + item.compared + " 项数字"
          : item.compared === 0
            ? "仅核对状态，未核对数字"
            : "历史申请，未记录数字对账"}
      </p>
      {item.issue && <p className="text-destructive">{item.issue}</p>}
      {item.changed && (
        <p className="text-destructive">
          受众或能力已变化，无法执行或发布，请重新提交。
        </p>
      )}
      <details>
        <summary className="cursor-pointer">查看审核内容</summary>
        <div className="space-y-2 pt-3 break-all">
          {item.body.steps.map((s, i) => (
            <p key={s.asset_id}>
              指标 {i + 1}　{item.asset_names?.[i] ?? s.asset_id} · V{s.version}{" "}
              · {s.group || "汇总"}
            </p>
          ))}
          <p>报告规则　{item.body.rules.join("、") || "无"}</p>
          <p>调度问法　{item.body.questions.join("、") || "无"}</p>
          <p>回归月份　{item.body.cases.map((c) => c.month).join("、")}</p>
          <p>
            制度　
            {item.body.references.map((r) => r.edition).join("、") || "无"}
          </p>
          <p>申请账号编号　{item.author}</p>
          <p>申请单　{item.id}</p>
        </div>
      </details>
      {item.reason && <p>审核意见　{item.reason}</p>}
      {item.separate_publisher_needed && item.status === "approved" && (
        <p role="status">请由其他具备发布权限的账号发布。</p>
      )}
      {buttons.length > 0 && (
        <>
          <input
            className={field}
            placeholder="填写审核或变更理由"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            {buttons.map((action) => (
              <Button
                key={action}
                variant={
                  action === "reject" || action === "disable"
                    ? "outline"
                    : action === "revoke"
                      ? "destructive"
                      : "default"
                }
                disabled={
                  busy ||
                  reason.trim().length < 2 ||
                  (item.changed &&
                    !["disable", "reject", "revoke"].includes(action))
                }
                onClick={() => {
                  if (
                    action !== "revoke" ||
                    window.confirm(
                      "撤销会阻止该绑定的执行和历史查看。确认撤销？",
                    )
                  ) {
                    void act(action);
                  }
                }}
              >
                {operations[action]}
              </Button>
            ))}
          </div>
        </>
      )}
      {notice && <p role="status">{notice}</p>}
      {published && item.live && canOpenRouting && (
        <Button size="sm" variant="outline" asChild>
          <Link href={withAdminScope(ADMIN_PAGES.routing, { tab: "samples" })}>
            前往调度中心添加试问样本
          </Link>
        </Button>
      )}
    </article>
  );
}

export function Reviews({
  context,
  canOpenRouting = false,
}: {
  context: Context;
  canOpenRouting?: boolean;
}) {
  const { data, root } = context;
  const [filter, change] = useState(firstPage);
  const extra = !!filter.state || !!filter.search || filter.page > 1;
  const [response, setResponse] = useState<{
    root: string;
    filter: typeof filter;
    source: Workspace;
    page?: Workspace;
  }>();
  useEffect(() => {
    if (!extra) return;
    const controller = new AbortController();
    const query = new URLSearchParams({
      review_page: String(filter.page),
      review_state: filter.state,
      review_search: filter.search,
    });
    // 筛选、切换应用或审批刷新时丢弃旧的请求，避免旧审批单出现在新应用。
    void api<Workspace>(`${root}?${query}`, undefined, controller.signal)
      .then((page) => {
        if (!controller.signal.aborted)
          setResponse({ root, filter, source: data, page });
      })
      .catch(() => {
        if (!controller.signal.aborted)
          setResponse({ root, filter, source: data });
      });
    return () => controller.abort();
  }, [extra, data, root, filter]);
  const current =
    response?.root === root &&
    response.filter === filter &&
    response.source === data
      ? response
      : undefined;
  const view = extra ? current?.page : data;
  return (
    <div className="grid items-start gap-4 text-sm xl:grid-cols-[minmax(0,1fr)_360px]">
      <div className="space-y-4">
        <ReviewFilter
          value={filter}
          change={change}
          states={{
            pending: "待审核",
            approved: "待发布",
            published: "已发布",
            rejected: "已驳回",
            revoked: "已撤销",
          }}
          placeholder="申请、草稿或智能体编号"
        />
        {view && (
          <Pager
            label="审批与版本"
            page={filter.page}
            count={view.review_meta?.count ?? view.reviews.length}
            size={50}
            change={(page) => change({ ...filter, page })}
          />
        )}
        {!view && (
          <p role="status">
            {current ? "加载失败，请重新查询" : "正在加载审批单…"}
          </p>
        )}
        {view && !view.reviews.length && (
          <p className={panel}>当前没有共享申请</p>
        )}
        {view?.reviews.map((item) => (
          <Card
            key={item.id}
            context={context}
            item={item}
            canOpenRouting={canOpenRouting}
          />
        ))}
      </div>
      {data.events.length > 0 && (
        <section className={panel}>
          <h2 className="font-semibold">近期操作</h2>
          <div className="max-h-[65vh] space-y-3 overflow-auto">
            {data.events.map((e, i) => (
              <div className="flex justify-between gap-3 border-b pb-2" key={i}>
                <div>
                  {operations[e.operation] ?? e.operation} ·{" "}
                  {e.outcome === "ok" ? "成功" : e.outcome}
                  <p className="text-muted-foreground text-xs">
                    {e.target.slice(0, 8)}
                  </p>
                </div>
                <time className="text-muted-foreground text-xs">
                  {new Date(e.created_at).toLocaleString("zh-CN")}
                </time>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
