"use client";

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  applicationLink,
  withAdminScope,
} from "@/core/organization/admin-links";
import { directoryApi } from "@/core/organization/directory";

type Rate = {
  numerator: number | null;
  denominator: number | null;
  status: string;
};
type Target = "sources" | "metrics" | "roles" | "quality";
type Connection = {
  source_id: string;
  source: string;
  status: string;
  checked_at: string | null;
  last_result: string | null;
  duration_ms: number | null;
};
type FieldIssue = {
  source_id: string;
  source: string;
  table: string;
  field: string;
  category: string;
  missing: string[];
};
type AuthorizationIssue = {
  source_id: string;
  source: string;
  metric: string;
  status: string;
};
type Scorecard = {
  collected_at: string;
  enabled: boolean;
  connections: Rate & {
    covered: number;
    items: Connection[];
    duration_status: string;
    freshness_hours: number;
  };
  fields: Rate & {
    requirements: Record<string, Rate>;
    items: FieldIssue[];
    truncated: boolean;
  };
  authorization: Rate & {
    coverage?: { checked: number; total: number; next_cursor: string | null };
    role_permission: Rate;
    role_assignment: Rate;
    valid_assignment: Rate;
    items: AuthorizationIssue[];
    truncated: boolean;
  };
  quality: Rate & {
    counts: Record<string, number>;
    pending_retest: number;
    last_test_at: string | null;
  };
  answers: Rate & {
    counts: Record<string, number>;
    outcomes: Record<string, number>;
    from: string;
    last_request_at: string | null;
    mean_ms: number | null;
    accuracy: Rate;
    minimum_interpretation_n: number;
  };
};

const states: Record<string, string> = {
  complete: "已齐备",
  action_required: "待处理",
  no_sources: "无启用来源",
  unsupported: "未接入探测台账",
  unchecked: "未验证",
  stale: "已过期",
  healthy: "通过",
  failed: "失败",
  no_published_fields: "无已发布字段",
  no_published_metrics: "无已发布指标",
  not_applicable: "不适用",
  no_cases: "无用例",
  unpublished: "尚未发布",
  no_requests: "近 30 天无请求",
  low_sample: "样本较少",
  observed: "已有观测",
  no_independent_labels: "未接入独立人工标注",
  invalid_metric: "指标定义或关联依赖无效",
  no_role_permission: "缺少依赖表的角色许可",
  no_assignment: "相关角色未分配",
  no_valid_assignment: "缺少有效的应用成员角色分配",
  no_scope: "角色具备有效分配，缺少组织范围",
  stale_catalog: "已发布字典核验过期",
  scope_or_field_blocked: "字段许可或组织范围无法通过查询计划校验",
  incomplete_review: "分配较多，仍有待核验项",
};
const fields: Record<string, string> = {
  definition: "释义",
  unit: "单位",
  glossary: "当前版术语",
  glossary_stale: "复核术语版本",
};
const caseLabels: Record<string, string> = {
  passed: "当前版通过",
  failed: "当前版未通过",
  stale: "旧结果",
  never_run: "尚未执行",
};
const answerLabels: Record<string, string> = {
  success: "成功",
  missing_data: "缺数",
  no_access: "无权",
  no_match: "未匹配",
  system_error: "系统故障",
  needs_clarification: "需澄清",
  drift: "口径变化",
  other: "其他",
};
const outcomeLabels: Record<string, string> = {
  ok: "已完成查询",
  empty: "无可用数据",
  denied: "权限不足",
  miss: "未命中",
  ambiguous: "有歧义",
  condition: "需补充条件",
  drift: "口径变化",
  read_error: "来源异常",
  timeout: "超时",
};

function time(value: string | null) {
  return value ? new Date(value).toLocaleString() : "暂无记录";
}

function Ratio({ value }: { value: Rate }) {
  return (
    <span className="text-muted-foreground text-xs">
      {value.denominator !== null && (
        <span className="text-foreground tabular-nums">
          {value.numerator} / {value.denominator} ·{" "}
        </span>
      )}
      {states[value.status] ?? value.status}
    </span>
  );
}

function Part({
  title,
  value,
  action,
  children,
}: {
  title: string;
  value: Rate;
  action?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section className="space-y-2 rounded-xl border p-4">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <div>
          <h4 className="font-medium">{title}</h4>
          <Ratio value={value} />
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

function Counts({
  values,
  labels,
}: {
  values: Record<string, number>;
  labels: Record<string, string>;
}) {
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-3">
      {Object.entries(values).map(([key, count]) => (
        <div className="flex justify-between gap-2" key={key}>
          <dt className="text-muted-foreground">{labels[key] ?? "其他"}</dt>
          <dd className="tabular-nums">{count}</dd>
        </div>
      ))}
    </dl>
  );
}

function HealthDetails({
  aid,
  data,
  onOpen,
}: {
  aid: string;
  data: Scorecard;
  onOpen?: (target: Target) => void;
}) {
  const { connections, authorization, quality, answers } = data;
  const fieldCheck = data.fields;
  function action(target: Target, label: string) {
    return (
      onOpen && (
        <Button size="sm" variant="outline" onClick={() => onOpen(target)}>
          {label}
        </Button>
      )
    );
  }
  return (
    <div className="space-y-3">
      <p className="text-muted-foreground text-xs">
        采集时间 {time(data.collected_at)}
        {!data.enabled && " · 应用已停用"}
      </p>
      <div className="grid items-start gap-3 lg:grid-cols-2">
        <Part
          title="连接健康"
          value={connections}
          action={action("sources", "查看来源")}
        >
          <p className="text-muted-foreground text-xs">
            有效探测覆盖 {connections.covered} / {connections.denominator} ·{" "}
            {connections.freshness_hours} 小时有效 · 探测耗时暂无记录
          </p>
          {connections.items.length > 0 && (
            <ul className="space-y-1 text-xs">
              {connections.items.map((item) => (
                <li
                  className="flex flex-wrap items-center justify-between gap-2 break-words"
                  key={item.source_id}
                >
                  <span>
                    {item.source} · {states[item.status]}
                    {item.checked_at && ` · ${time(item.checked_at)}`}
                    {item.status === "stale" &&
                      item.last_result &&
                      ` · 上次${states[item.last_result]}`}
                    {item.duration_ms !== null && ` · ${item.duration_ms} 毫秒`}
                  </span>
                  {item.status !== "healthy" &&
                    item.status !== "unsupported" && (
                      <Link
                        href={applicationLink("sources", { app: aid })}
                        className="text-primary shrink-0 underline underline-offset-4"
                      >
                        去验证
                      </Link>
                    )}
                </li>
              ))}
            </ul>
          )}
        </Part>
        <Part
          title="字段字典完整度"
          value={fieldCheck}
          action={action("metrics", "查看字段与指标")}
        >
          <ul className="space-y-1 text-xs">
            {Object.entries(fieldCheck.requirements).map(([key, value]) => (
              <li key={key}>
                {fields[key]} <Ratio value={value} />
              </li>
            ))}
          </ul>
          {fieldCheck.items.length > 0 && (
            <details className="text-xs">
              <summary className="cursor-pointer">
                查看待补字段{fieldCheck.truncated && "（前 100 项）"}
              </summary>
              <ul className="mt-2 max-h-56 space-y-1 overflow-auto">
                {fieldCheck.items.map((item) => (
                  <li
                    className="flex flex-wrap items-center justify-between gap-2 break-words"
                    key={JSON.stringify([
                      item.source_id,
                      item.table,
                      item.field,
                    ])}
                  >
                    <span>
                      {item.source} / {item.table} / {item.field} ·{" "}
                      {item.category} · 待补{" "}
                      {item.missing.map((key) => fields[key]).join("、")}
                    </span>
                    <Link
                      href={applicationLink("knowledge", {
                        app: aid,
                        source: item.source_id,
                        section: "fields",
                      })}
                      className="text-primary shrink-0 underline underline-offset-4"
                    >
                      去补全
                    </Link>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </Part>
        <Part
          title="授权闭环与安全范围"
          value={authorization}
          action={action("roles", "查看角色分配")}
        >
          <ul className="space-y-1 text-xs">
            <li>
              依赖表存在角色许可 <Ratio value={authorization.role_permission} />
            </li>
            <li>
              相关角色已分配 <Ratio value={authorization.role_assignment} />
            </li>
            <li>
              相关分配对应用成员有效{" "}
              <Ratio value={authorization.valid_assignment} />
            </li>
          </ul>
          <p className="text-muted-foreground text-xs">
            分母为已发布来源指标。安全范围按实时组织权限和查询计划核验。
          </p>
          {authorization.items.length > 0 && (
            <details className="text-xs">
              <summary className="cursor-pointer">
                查看待处理指标{authorization.truncated && "（前 100 项）"}
              </summary>
              <ul className="mt-2 max-h-56 space-y-1 overflow-auto">
                {authorization.items.map((item, index) => (
                  <li
                    className="flex flex-wrap items-center justify-between gap-2 break-words"
                    key={JSON.stringify([item.source_id, item.metric, index])}
                  >
                    <span>
                      {item.source} / {item.metric} ·{" "}
                      {states[item.status] ?? item.status}
                    </span>
                    <Link
                      href={
                        item.status === "invalid_metric" ||
                        item.status === "stale_catalog"
                          ? applicationLink("metrics", {
                              app: aid,
                              source: item.source_id,
                              metric: item.metric,
                              section: "metrics",
                            })
                          : withAdminScope(ADMIN_PAGES.roles, {
                              app: aid,
                              source: item.source_id,
                            })
                      }
                      className="text-primary shrink-0 underline underline-offset-4"
                    >
                      {item.status === "invalid_metric" ||
                      item.status === "stale_catalog"
                        ? "去修复"
                        : "去授权"}
                    </Link>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </Part>
        <Part
          title="当前发布版本质量用例"
          value={quality}
          action={action("quality", "查看质量用例")}
        >
          <p className="text-muted-foreground text-xs">
            最近测试 {time(quality.last_test_at)} · 待复测或首测{" "}
            {quality.pending_retest}
          </p>
          {quality.denominator === 0 && quality.status === "unpublished" && (
            <p className="text-muted-foreground text-xs">无用例</p>
          )}
          {quality.denominator !== 0 && (
            <Counts values={quality.counts} labels={caseLabels} />
          )}
        </Part>
        <Part title="近 30 天问答成功与性能" value={answers}>
          <p className="text-muted-foreground text-xs">
            起始 {time(answers.from)} · 最近请求 {time(answers.last_request_at)}{" "}
            · 平均耗时{" "}
            {answers.mean_ms === null ? "暂无记录" : `${answers.mean_ms} 毫秒`}
          </p>
          {answers.status === "low_sample" && (
            <p className="text-muted-foreground text-xs">
              少于 {answers.minimum_interpretation_n} 次请求，仅供排查。
            </p>
          )}
          {answers.denominator !== 0 && (
            <>
              <Counts values={answers.counts} labels={answerLabels} />
              <details className="text-xs">
                <summary className="cursor-pointer">查看诊断明细</summary>
                <Counts values={answers.outcomes} labels={outcomeLabels} />
              </details>
            </>
          )}
          <p className="text-xs">
            回答准确率 <Ratio value={answers.accuracy} />
          </p>
        </Part>
      </div>
    </div>
  );
}

export function HealthScorecard(props: {
  aid: string;
  onOpen?: (target: Target) => void;
}) {
  return <HealthView key={props.aid} {...props} />;
}

function HealthView({
  aid,
  onOpen,
}: {
  aid: string;
  onOpen?: (target: Target) => void;
}) {
  const [snapshot, setSnapshot] = useState<Scorecard>();
  const [error, setError] = useState("");
  const [after, setAfter] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const stop = new AbortController();
    void directoryApi<Scorecard>(
      after
        ? `applications/${encodeURIComponent(aid)}/health?after=${encodeURIComponent(after)}`
        : `applications/${encodeURIComponent(aid)}/health`,
      "GET",
      undefined,
      stop.signal,
    )
      .then((result) => {
        if (!stop.signal.aborted) setSnapshot(result);
      })
      .catch(() => {
        if (!stop.signal.aborted)
          setError("暂时无法读取应用健康度，请刷新重试。");
      })
      .finally(() => {
        if (!stop.signal.aborted) setLoading(false);
      });
    return () => stop.abort();
  }, [aid, refresh, after]);

  return (
    <section className="space-y-3 text-sm" aria-label="应用资产健康度">
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-semibold">应用资产健康度</h3>
        <Button
          variant="outline"
          size="sm"
          disabled={loading}
          onClick={() => {
            setLoading(true);
            setError("");
            setAfter("");
            setRefresh((value) => value + 1);
          }}
        >
          刷新
        </Button>
      </div>
      {snapshot?.authorization.coverage && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          本批核查 {snapshot.authorization.coverage.checked} 个账号，候选共{" "}
          {snapshot.authorization.coverage.total} 个。
          {after
            ? "当前仅显示续查批次，刷新回到首批。"
            : "已找到合规授权的指标会停止继续查找。"}
          {snapshot.authorization.coverage.next_cursor && (
            <Button
              variant="outline"
              size="sm"
              disabled={loading}
              onClick={() => {
                setError("");
                setLoading(true);
                setAfter(snapshot.authorization.coverage?.next_cursor ?? "");
              }}
            >
              继续核查下一批
            </Button>
          )}
        </div>
      )}
      {loading && (
        <p className="text-muted-foreground text-xs" role="status">
          正在读取治理记录…
        </p>
      )}
      {error && (
        <p className="text-destructive text-sm" role="alert">
          {error}
        </p>
      )}
      {snapshot && <HealthDetails aid={aid} data={snapshot} onOpen={onOpen} />}
    </section>
  );
}
