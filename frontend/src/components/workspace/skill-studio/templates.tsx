import { useState } from "react";

import { Button } from "@/components/ui/button";

import { api, type Context, type Draft, type Step } from "./api";
import { field, panel } from "./fields";
import { type Template, templates } from "./template-catalog";
import {
  emptySelection,
  matchTemplate,
  templateOptions,
  templateSteps,
} from "./template-match";

type Direction = NonNullable<Step["ranking"]>;

function rankLabel(direction: Direction, limit: number) {
  return (direction === "top" ? "前" : "后") + limit + "名";
}

function TemplateForm({
  template,
  context,
  onSaved,
}: {
  template: Template;
  context: Context;
  onSaved: (draft: Draft) => void;
}) {
  const { root, data, busy, run, reload } = context;
  const [selections, setSelections] = useState(() =>
    template.roles.map(emptySelection),
  );
  const [ranking, setRanking] = useState<Direction>("");
  const options = templateOptions(template, data.assets);
  const choices = selections.map(({ key }, index) =>
    options[index]?.find((candidate) => candidate.key === key),
  );
  const steps = templateSteps(template, choices, selections, ranking);
  const ready =
    steps.length === template.roles.length &&
    new Set(steps.map((step) => step.asset_id)).size === steps.length;
  const limit = template.rankingLimit;
  const label = limit && ranking ? rankLabel(ranking, limit) : "";
  const order = ranking === "top" ? "由高到低" : "由低到高";
  const rule = label
    ? `按当期值${order}展示${label}。${template.rule}`
    : template.rule;
  const purpose = template.purpose + (label ? `展示${label}。` : "");

  function select(index: number, key: string, group: string) {
    setSelections((before) =>
      before.map((value, offset) =>
        offset === index ? { key, group, locked: Boolean(key) } : value,
      ),
    );
  }

  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!ready || busy) return;
        void run(async () => {
          const draft = await api<Draft>(`${root}/drafts`, {
            revision: 0,
            body: {
              title: label ? `${template.title} · ${label}` : template.title,
              purpose,
              steps,
              rules: [rule],
              questions: [],
              references: [],
              cases: [],
            },
          });
          onSaved(draft);
          await reload();
        });
      }}
    >
      <p className="text-muted-foreground text-sm">{purpose}</p>
      {limit && (
        <label className="block space-y-1 text-sm">
          <span>排名方向</span>
          <select
            className={field}
            disabled={busy}
            value={ranking}
            onChange={(event) => setRanking(event.target.value as Direction)}
          >
            <option value="">每份榜单只能选一个方向</option>
            <option value="top">{rankLabel("top", limit)}（由高到低）</option>
            <option value="bottom">
              {rankLabel("bottom", limit)}（由低到高）
            </option>
          </select>
        </label>
      )}
      <fieldset disabled={busy} className="grid gap-3 sm:grid-cols-2">
        {template.roles.map((role, index) => {
          const choice = choices[index];
          const asset = choice?.asset;
          const selection = selections[index];
          if (!selection) return null;
          const occupied = new Set(
            choices.flatMap((item, offset) =>
              item && offset !== index ? [item.asset.id] : [],
            ),
          );
          const available = (options[index] ?? []).filter(
            (item) => !occupied.has(item.asset.id),
          );
          const invalid =
            Boolean(selection.key) &&
            (!asset ||
              (selection.group && !asset.groups.includes(selection.group)));
          const required = template.requiredGroup;
          return (
            <div key={role.label} className="space-y-2">
              <label className="block space-y-1 text-sm">
                <span>{role.label}</span>
                <select
                  className={field}
                  value={invalid ? "" : selection.key}
                  onChange={(event) =>
                    select(index, event.target.value, required ?? "")
                  }
                >
                  <option value="">请选择已审核的指标版本</option>
                  {available.map(({ key, asset: option, confirm }) => (
                    <option key={key} value={key}>
                      {option.name} · V{option.version} · {option.unit}
                      {confirm ? " · 需核对定义" : ""}
                    </option>
                  ))}
                  {data.assets
                    .filter(
                      (item) =>
                        item.enabled && !item.stale && occupied.has(item.id),
                    )
                    .map((item) => (
                      <option
                        disabled
                        key={item.id + "/" + item.version}
                        value={item.id + "/" + item.version}
                      >
                        {item.name} · V{item.version} · 已在其他位置使用
                      </option>
                    ))}
                </select>
              </label>
              <div role="status" className="text-muted-foreground text-sm">
                {invalid ? (
                  selection.locked ? (
                    "已锁定的版本或分组不可用，请重新选择。"
                  ) : (
                    "原匹配已失效，请重新匹配。"
                  )
                ) : choice ? (
                  <p>
                    {selection.locked ? "手选已锁定" : "目录匹配"} ·{" "}
                    {choice.evidence}
                    <br />
                    {choice.asset.meaning}
                  </p>
                ) : !available.length ? (
                  `未找到符合“${role.label}”用途${required ? "且能按" + required + "分组" : ""}的可用指标，请核对目录或申请补充。`
                ) : available.length > 1 ? (
                  "有多个候选口径或版本，请手动选择。"
                ) : available[0]?.confirm ? (
                  "仅在定义中提到相关概念，请手动核对。"
                ) : null}
              </div>
              {selection.locked && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => select(index, "", "")}
                >
                  解除锁定并清空
                </Button>
              )}
              {asset && !invalid && !required && asset.groups.length > 0 && (
                <label className="block space-y-1 text-sm">
                  <span>{role.label}分组</span>
                  <select
                    className={field}
                    value={selection.group}
                    onChange={(event) =>
                      select(index, selection.key, event.target.value)
                    }
                  >
                    <option value="">授权范围汇总</option>
                    {asset.groups.map((group) => (
                      <option key={group} value={group}>
                        {group}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
          );
        })}
      </fieldset>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" size="sm" disabled={busy || !ready}>
          保存为可编辑草稿
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy || !data.assets.length}
          onClick={() =>
            setSelections((before) => matchTemplate(template, options, before))
          }
        >
          一键智能匹配指标
        </Button>
      </div>
    </form>
  );
}

export function BlueprintTemplates({
  context,
  onSaved,
}: {
  context: Context;
  onSaved: (draft: Draft) => void;
}) {
  const [selected, setSelected] = useState("");
  const template = templates.find((item) => item.id === selected);
  return (
    <section className={panel}>
      <h2 className="font-semibold">业务技能模板</h2>
      <label className="block space-y-1 text-sm">
        <span>选择模板</span>
        <select
          className={field}
          value={selected}
          disabled={context.busy}
          onChange={(event) => setSelected(event.target.value)}
        >
          <option value="">请选择模板</option>
          {templates.map(({ id, title }) => (
            <option key={id} value={id}>
              {title}
            </option>
          ))}
        </select>
      </label>
      {template && (
        <TemplateForm
          key={context.root + "/" + template.id}
          template={template}
          context={context}
          onSaved={onSaved}
        />
      )}
    </section>
  );
}
