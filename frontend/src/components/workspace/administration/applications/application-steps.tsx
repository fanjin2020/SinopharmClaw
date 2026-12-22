import {
  applicationSteps,
  type ApplicationStep,
} from "@/core/organization/admin-links";
import type { Application } from "@/core/organization/applications";
import { cn } from "@/lib/utils";

export const applicationStepLabels: Record<ApplicationStep, string> = {
  overview: "基础与使用范围",
  sources: "数据连接与选表",
  knowledge: "字段与指标",
  quality: "质量验收",
};

export function ApplicationSteps({
  app,
  active,
  busy,
  select,
}: {
  app: Application;
  active: ApplicationStep;
  busy: boolean;
  select: (step: ApplicationStep) => void;
}) {
  const sources = app.sources.filter(
    (source) => source.enabled && source.kind !== "web",
  );
  const published = sources.filter((source) => source.published).length;
  const status = {
    overview: app.id
      ? app.enabled
        ? "已保存 · 已启用"
        : "已保存 · 已停用"
      : "待保存应用",
    sources: sources.length
      ? sources.length + " 个启用的业务来源"
      : "待接入业务来源",
    knowledge: sources.length
      ? "已发布 " + published + " / " + sources.length + " 个来源"
      : "待准备业务字段",
    quality: published ? "查看用例及最近结果" : "发布指标后可复测",
  };
  return (
    <nav aria-label="应用配置步骤">
      <ol className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        {applicationSteps.map((step) => (
          <li key={step}>
            <button
              type="button"
              aria-current={active === step ? "step" : undefined}
              className={cn(
                "w-full space-y-1 rounded-lg border px-3 py-2.5 text-left disabled:opacity-60",
                active === step
                  ? "border-primary bg-accent"
                  : "hover:bg-muted/50",
              )}
              disabled={busy || (!app.id && step !== "overview")}
              onClick={() => select(step)}
            >
              <span className="block text-sm font-medium">
                {applicationStepLabels[step]}
              </span>
              <span className="text-muted-foreground block text-xs">
                {status[step]}
              </span>
            </button>
          </li>
        ))}
      </ol>
    </nav>
  );
}
