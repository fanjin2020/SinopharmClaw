import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";

import {
  api,
  type Blueprint,
  type Context,
  type Draft,
  type Published,
} from "./api";

export function CopyDraft({
  context,
  published,
  onSaved,
}: {
  context: Context;
  published: Published;
  onSaved: (draft: Draft) => void;
}) {
  const { data, busy, root, run, reload } = context;
  if (!data.actions.includes("author") || !published.charts?.length)
    return null;

  // 只取公开任务与声明式步骤。发布记录今后新增的字段也不随副本提交。
  const body: Blueprint = {
    title: [...published.title].slice(0, 76).join("") + "（副本）",
    purpose: published.purpose,
    steps: published.charts.map((step) => ({
      asset_id: step.asset_id,
      version: step.version,
      group: step.group,
      chart: step.chart,
      ranking: step.ranking,
      limit: step.limit,
      diagnostics: step.diagnostics,
      distribution: step.distribution,
      factor_asset: step.factor_asset,
      method: step.method,
    })),
    rules: [],
    questions: [],
    references: [],
    cases: [],
  };
  const create = () =>
    void run(async () => {
      const draft = await api<Draft>(`${root}/drafts`, { revision: 0, body });
      onSaved(draft);
      await reload();
    });
  return (
    <Dialog
      key={[root, published.agent_id, published.id, published.revision].join(
        "/",
      )}
    >
      <DialogTrigger asChild>
        <Button type="button" size="sm" variant="outline" disabled={busy}>
          复制为我的草稿
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[90dvh] overflow-y-auto text-sm break-words">
        <DialogHeader>
          <DialogTitle>核对草稿内容</DialogTitle>
          <DialogDescription>
            从 {published.agent_name} 的《{published.title}》V
            {published.revision} 创建个人草稿，原技能保持不变。
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-1 rounded-lg border p-3">
          <h3 className="font-medium">
            继承名称、业务任务和 {body.steps.length} 个步骤
          </h3>
          <p>{body.title}</p>
          <p>{body.purpose}</p>
          <p className="text-muted-foreground">
            保留指标版本、分组、排名和图表设置。
          </p>
        </div>
        <div className="space-y-1">
          <h3 className="font-medium">需重新补充</h3>
          <p>
            请按需填写业务规则、示例问法和制度引用，重新准备回归用例与独立对账基准。
          </p>
          <p>
            不继承受限规则、审批结果、智能体绑定或发布权。共享前需重新试跑并提交审核。
          </p>
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              取消
            </Button>
          </DialogClose>
          <DialogClose asChild>
            <Button type="button" disabled={busy} onClick={create}>
              确认创建草稿
            </Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
