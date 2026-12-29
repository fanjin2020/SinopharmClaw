import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  scrollToLineageTarget,
  withAdminScope,
} from "@/core/organization/admin-links";

import { firstPage, Pager, ReviewFilter } from "../review-paging";

import {
  api,
  type Context,
  type Draft,
  type Review,
  type Workspace,
} from "./api";
import { field, panel } from "./fields";
import { ReviewSummary } from "./review-summary";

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
  sync_assets: "同步指标",
  parallel: "并列对比",
};

const destinations: Record<string, string> = {
  purpose: "业务任务",
  steps: "指标与展示",
  rules: "报告规则",
  questions: "调度问法",
  references: "适用制度",
  cases: "回归案例",
  balance: "数字对账",
  submit: "共享设置",
};

function returnTag(key: string) {
  return Object.hasOwn(destinations, key)
    ? "【" + destinations[key] + "】"
    : "";
}

function openDraft(edit: (draft: Draft) => void, draft: Draft, key: string) {
  edit(draft);
  // 只在当前作者的对应草稿中定位。旧意见没有位置标记时保留编辑器默认焦点。
  if (!Object.hasOwn(destinations, key)) return;
  window.requestAnimationFrame(() => {
    const editor = [
      ...document.querySelectorAll<HTMLElement>("[data-review-draft]"),
    ].find((node) => node.dataset.reviewDraft === draft.id);
    const section = editor?.querySelector<HTMLElement>(
      `[data-review-field="${key}"]`,
    );
    if (!section) return;
    if (section instanceof HTMLDetailsElement) section.open = true;
    const control = section.querySelector<HTMLElement>(
      key === "steps" ? "select" : "textarea, input, select, button",
    );
    if (!control) section.tabIndex = -1;
    (control ?? section).focus({ preventScroll: true });
    section.scrollIntoView({ block: "nearest" });
  });
}

type Edit = (draft: Draft) => void;

function Card({
  context,
  item,
  canOpenRouting,
  onEdit,
}: {
  context: Context;
  item: Review;
  canOpenRouting: boolean;
  onEdit?: Edit;
}) {
  const { root, data, run, reload, busy } = context;
  const [reason, setReason] = useState("");
  const [destination, setDestination] = useState("");
  const rejection = returnTag(destination) + reason.trim();
  const returned =
    item.own &&
    item.status === "rejected" &&
    !item.content_restricted &&
    data.actions.includes("author") &&
    data.drafts.find((draft) => draft.id === item.draft_id);
  const location =
    Object.keys(destinations).find((key) =>
      item.reason.startsWith(returnTag(key)),
    ) ?? "";
  const canReview = data.actions.includes("review") && !item.own;
  const canPublish = data.actions.includes("publish");
  const [notice, setNotice] = useState("");
  const [published, setPublished] = useState(false);
  const buttons: string[] = [];
  if (item.status === "pending" && canReview) {
    if (!item.content_restricted && !item.revoked) buttons.push("approve");
    buttons.push("reject");
  }
  if (canPublish && !item.revoked) {
    if (item.live) buttons.push("disable", "revoke");
    else if (
      !item.content_restricted &&
      !item.own &&
      item.status === "approved" &&
      !item.separate_publisher_needed
    )
      buttons.push("publish");
    else if (
      !item.content_restricted &&
      !item.own &&
      item.status === "published"
    )
      buttons.push("rollback");
    if (!item.live && item.current_binding) buttons.push("revoke");
  }
  const act = (action: string) =>
    run(async () => {
      const r = await api<{ conflicts: number }>(
        `${root}/reviews/${encodeURIComponent(item.id)}`,
        {
          action,
          reason: action === "reject" ? rejection : reason.trim(),
          epoch: item.epoch,
        },
      );
      setReason("");
      setDestination("");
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
      className={panel + " wrap-anywhere"}
      id={"lineage-review-" + item.id}
      ref={scrollToLineageTarget}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <b>
          {item.content_restricted ? "受限申请" : item.body.title} · V
          {item.revision}
        </b>
        <span className="bg-secondary rounded-md px-2 py-1">
          {item.revoked
            ? "已撤销"
            : item.live
              ? "已绑定"
              : item.current_binding
                ? "已退役"
                : states[item.status]}
        </span>
      </div>
      <p className="text-muted-foreground">
        {item.target ?? "目标已失效"} ·{" "}
        {item.everyone ? "应用全员" : "指定成员"} ·{" "}
        {item.automatic ? "自动调度和手选" : "仅手选"}
        {item.own ? " · 我的申请" : ""}
      </p>
      {item.issue && (
        <p className="text-destructive">
          资产、制度或已发布来源发生变化，请复核映射与版本。
        </p>
      )}
      {item.changed && (
        <p className="text-destructive">
          受众或能力已变化，无法执行或发布，请重新提交。
        </p>
      )}
      <ReviewSummary item={item} />
      {!item.content_restricted && item.reason && (
        <p>审核意见　{item.reason}</p>
      )}
      {returned && (
        <div className="space-y-2">
          {onEdit ? (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => openDraft(onEdit, returned, location)}
            >
              {location ? "修改" + destinations[location] : "返回草稿修改"} ·
              修订 {returned.revision}
            </Button>
          ) : (
            <p>请先回到“我的草稿”完成当前编辑。</p>
          )}
          <p className="text-muted-foreground">
            修改后请保存并重新试跑，再提交独立审核。
          </p>
        </div>
      )}
      {item.separate_publisher_needed && item.status === "approved" && (
        <p role="status">请由其他具备发布权限的账号发布。</p>
      )}
      {buttons.length > 0 && (
        <>
          {buttons.includes("reject") && !item.content_restricted && (
            <label className="block space-y-1">
              退回修改项
              <select
                className={field}
                value={destination}
                onChange={(e) => setDestination(e.target.value)}
              >
                <option value="">可选，仅驳回时附上</option>
                {Object.entries(destinations).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          )}
          <input
            aria-label="审核或变更理由"
            className={field}
            placeholder="填写审核或变更理由"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          {[...rejection].length > 500 && (
            <p role="alert">理由连同修改项最多 500 字，请缩短。</p>
          )}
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
                  [...reason.trim()].length < 2 ||
                  [...(action === "reject" ? rejection : reason.trim())]
                    .length > 500 ||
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
  onEdit,
}: {
  context: Context;
  canOpenRouting?: boolean;
  onEdit?: Edit;
}) {
  const { data, root } = context;
  const [filter, change] = useState(firstPage);
  // 主动清空筛选也是一次新查询，不能恢复上一次授权下缓存的首屏。
  const extra = filter !== firstPage;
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
  const canViewEvents = view?.actions.some(
    (action) => action === "review" || action === "publish",
  );
  const events = canViewEvents ? view?.events : undefined;
  return (
    <div className="grid items-start gap-4 text-sm xl:has-[aside]:grid-cols-[minmax(0,1fr)_360px]">
      <div className="min-w-0 space-y-4">
        {view && view.reviews.length > 0 && (
          <p className="font-medium">
            本页待处理 · 待审核{" "}
            {
              view.reviews.filter(
                (item) => item.status === "pending" && !item.revoked,
              ).length
            }
            {" · 待发布 "}
            {
              view.reviews.filter(
                (item) => item.status === "approved" && !item.revoked,
              ).length
            }
            {" · 我的退回 "}
            {
              view.reviews.filter(
                (item) => item.own && item.status === "rejected",
              ).length
            }
          </p>
        )}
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
            key={root + "/" + item.id}
            context={{ ...context, data: view }}
            item={item}
            canOpenRouting={canOpenRouting}
            onEdit={onEdit}
          />
        ))}
      </div>
      {!!events?.length && (
        <aside className={panel}>
          <h2 className="font-semibold">本应用最近 {events.length} 条操作</h2>
          <p className="text-muted-foreground">
            操作完成仅表示请求成功，回归结论请查看申请时的核验记录。
          </p>
          <div className="max-h-[65vh] space-y-3 overflow-auto">
            {events.map((e, i) => (
              <div className="flex justify-between gap-3 border-b pb-2" key={i}>
                <div>
                  {e.operation === "disable"
                    ? "停用"
                    : Object.hasOwn(operations, e.operation)
                      ? operations[e.operation]
                      : "其他操作"}{" "}
                  ·{" "}
                  {e.outcome === "ok"
                    ? "完成"
                    : e.outcome === "403"
                      ? "受限，请复核执行权限"
                      : e.outcome === "409"
                        ? "冲突，请复核版本、期间和授权"
                        : e.outcome === "422"
                          ? "请检查输入条件"
                          : /^[45]\d\d$/.test(e.outcome)
                            ? "未完成，请核对后重试"
                            : "未分类"}
                </div>
                <time className="text-muted-foreground text-xs">
                  {new Date(e.created_at).toLocaleString("zh-CN")}
                </time>
              </div>
            ))}
          </div>
        </aside>
      )}
    </div>
  );
}
