import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";

import {
  api,
  type Asset,
  type Context,
  type RegistryData,
  type Ref,
} from "./api";
import { field, panel, month } from "./fields";

const actions = [
  ["author", "创作与试跑"],
  ["review", "审核共享"],
  ["publish", "发布与回滚"],
] as const;

export function Registry({ context }: { context: Context }) {
  const { run, root, data, reload, busy } = context;
  const [catalog, set] = useState<RegistryData>();
  const [failed, setFailed] = useState(false);
  const [choice, setChoice] = useState("");
  const [base, setBase] = useState<Asset>();
  const [name, setName] = useState("");
  const [meaning, setMeaning] = useState("");
  const [groups, setGroups] = useState("公司");
  const [person, setPerson] = useState("");
  const [minimum, setMinimum] = useState(1);
  const [closed, setClosed] = useState("");
  const [balance, setBalance] = useState(false);
  const [filter, setFilter] = useState("");
  const [exportable, setExportable] = useState(false);
  const [ref, setRef] = useState<Ref>({
    dataset: "",
    document: "",
    edition: "",
    valid_from: month(),
    valid_until: "",
    companies: [],
  });
  const refresh = async () => {
    set(await api<RegistryData>(root + "/registry"));
    setFailed(false);
    await reload();
  };
  useEffect(() => {
    let active = true;
    void api<RegistryData>(root + "/registry")
      .then((c) => {
        if (!active) return;
        set(c);
        const params = new URLSearchParams(window.location.search);
        const sid = params.get("source");
        if (sid && "/" + encodeURIComponent(params.get("app") ?? "") === root) {
          const matches = c.choices.filter((v) => v.source_id === sid);
          setFilter(sid);
          const first = matches[0];
          if (matches.length === 1 && first) {
            setChoice(String(c.choices.indexOf(first)));
            setName(first.name);
            setMeaning(first.meaning ?? "");
          }
        }
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
  }, [root]);
  if (!catalog)
    return failed ? (
      <Button onClick={() => void run(refresh)}>资产加载失败，重试</Button>
    ) : (
      <p>读取已审核目录…</p>
    );
  const source = choice === "" ? undefined : catalog.choices[Number(choice)];
  const edit = (a?: Asset) => {
    setBase(a);
    setFilter("");
    const index = a
      ? catalog.choices.findIndex((v) =>
          a.joint_id
            ? v.joint_id === a.joint_id
            : !!a.source_id &&
              v.source_id === a.source_id &&
              v.metric === a.metric,
        )
      : -1;
    setChoice(index < 0 ? "" : String(index));
    setBalance(a?.require_balance ?? false);
    setName(a?.name ?? "");
    setMeaning(a?.meaning ?? "");
    setGroups(a?.groups.join("、") ?? "公司");
    setMinimum(a?.minimum_people ?? 1);
    setPerson(a?.person_key ?? "");
    setClosed(a?.closed_through ?? "");
    setExportable(a?.allow_export ?? false);
  };
  const save = () =>
    run(async () => {
      if (!source) return;
      const { joint_id, source_id, metric } = source;
      const suffix = base
        ? "?asset_id=" + base.id + "&expected=" + base.version
        : "";
      await api(root + "/assets" + suffix, {
        joint_id,
        source_id,
        metric,
        name,
        meaning,
        groups: [
          ...new Set(
            groups
              .split(/[,，、]/)
              .map((x) => x.trim())
              .filter(Boolean),
          ),
        ],
        minimum_people: minimum,
        person_key: person.trim() || null,
        allow_export: exportable,
        require_balance: balance,
        closed_through: closed || null,
      });
      edit();
      await refresh();
    });
  return (
    <div className="grid items-start gap-5 text-sm xl:grid-cols-2">
      <div className="space-y-4">
        <section className={panel}>
          <h2 className="text-base font-semibold">
            {base ? "发布新口径 · 当前 V" + base.version : "登记业务指标"}
          </h2>
          <p className="text-muted-foreground">
            只映射已发布的数据库、内部接口和联合指标。新版本不会替换原有技能固定的口径。
          </p>
          <label className="block space-y-1">
            已发布来源（只显示当前应用）
            <select
              className={field}
              value={choice}
              onChange={(e) => {
                setChoice(e.target.value);
                if (!base) {
                  const selected = e.target.value
                    ? catalog.choices[Number(e.target.value)]
                    : undefined;
                  setName(selected?.name ?? "");
                  setMeaning(selected?.meaning ?? "");
                }
              }}
            >
              <option value="">选择指标</option>
              {catalog.choices.map((v, i) =>
                filter && v.source_id !== filter ? null : (
                  <option value={i} key={i}>
                    {v.source} / {v.name} · {v.unit}
                  </option>
                ),
              )}
            </select>
          </label>
          {filter && (
            <div>
              当前数据源有{" "}
              {catalog.choices.filter((v) => v.source_id === filter).length}{" "}
              个可登记指标。
              <Button variant="ghost" size="sm" onClick={() => setFilter("")}>
                查看全部来源
              </Button>
            </div>
          )}
          {!catalog.choices.length && (
            <p>请先在系统应用管理完成数据源学习和指标审核。</p>
          )}
          <label className="block space-y-1">
            业务名称
            <input
              className={field}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label className="block space-y-1">
            指标定义
            <textarea
              className={field}
              value={meaning}
              onChange={(e) => setMeaning(e.target.value)}
              placeholder="明确人群、期间、单位、去重和缺失处理"
            />
          </label>
          <label className="block space-y-1">
            允许分组
            <input
              className={field}
              value={groups}
              onChange={(e) => setGroups(e.target.value)}
              placeholder="用顿号分隔，留空仅支持汇总"
            />
          </label>
          <div className="grid grid-cols-2 gap-3">
            <label className="space-y-1">
              最低人数
              <input
                type="number"
                min={1}
                max={10000}
                className={field}
                value={minimum}
                onChange={(e) => setMinimum(Number(e.target.value))}
              />
            </label>
            <label className="space-y-1">
              结账截至（选填）
              <input
                type="month"
                className={field}
                value={closed}
                onChange={(e) => setClosed(e.target.value)}
              />
            </label>
          </div>
          <p className="text-muted-foreground text-xs">
            系统人力表内置人员去重。其他来源使用人数阈值时，需指定已启用的稳定人员键。分组请使用组织编码。
          </p>
          {!source?.joint_id && (
            <label className="block space-y-1">
              外部来源人员键（可选）
              <input
                value={person}
                className={field}
                onChange={(e) => setPerson(e.target.value)}
                placeholder="仅管理员可设置，字段须授予聚合权限"
              />
            </label>
          )}
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={balance}
              onChange={(e) => setBalance(e.target.checked)}
            />
            共享前强制逐组数字对账
          </label>
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={exportable}
              onChange={(e) => setExportable(e.target.checked)}
            />
            允许导出，仍检查调用人字段权限
          </label>
          <div className="flex gap-2">
            <Button
              disabled={
                busy || !source || !name.trim() || meaning.trim().length < 2
              }
              onClick={() => void save()}
            >
              {base ? "保存新版本" : "确认登记"}
            </Button>
            {base && (
              <Button variant="outline" onClick={() => edit()}>
                取消
              </Button>
            )}
          </div>
        </section>
        <section className={panel}>
          <h2 className="text-base font-semibold">
            口径版本 · {catalog.history.length}
          </h2>
          {catalog.history.map((a) => (
            <div
              key={a.id + a.version}
              className="flex flex-wrap items-center gap-2 border-t pt-3"
            >
              <div className="mr-auto">
                <b>
                  {a.name} · V{a.version}{" "}
                  {a.require_balance ? " · 必须对账" : ""}{" "}
                  {a.stale ? " · 来源口径已变，需复核" : ""}
                </b>
                <p className="text-muted-foreground">{a.meaning}</p>
              </div>
              {!catalog.history.some(
                (v) => v.id === a.id && v.version > a.version,
              ) && (
                <Button size="sm" variant="outline" onClick={() => edit(a)}>
                  新版本
                </Button>
              )}
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await api(
                      root +
                        "/assets/" +
                        a.id +
                        "/" +
                        a.version +
                        "?enabled=" +
                        String(!a.enabled),
                      {},
                    );
                    await refresh();
                  })
                }
              >
                {a.enabled ? "停用" : "启用"}
              </Button>
            </div>
          ))}
        </section>
      </div>
      <div className="space-y-4">
        <section className={panel}>
          <h2 className="text-base font-semibold">工坊角色权限</h2>
          <p className="text-muted-foreground">
            按应用配置。创作、审核和发布不增加公司或字段授权。作者不能批准自己的申请。
          </p>
          {!catalog.roles.length && <p>请先在角色管理中关联当前应用。</p>}
          {catalog.roles.map((role) => (
            <div key={role.id} className="space-y-2 border-t pt-3">
              <b>{role.name}</b>
              <div className="flex flex-wrap gap-4">
                {actions.map(([id, label]) => (
                  <label key={id} className="flex gap-2">
                    <input
                      type="checkbox"
                      checked={role.actions.includes(id)}
                      disabled={busy}
                      onChange={(e) => {
                        const next = e.target.checked
                          ? [...role.actions, id]
                          : role.actions.filter((x) => x !== id);
                        void run(async () => {
                          await api(root + "/roles/" + role.id, {
                            actions: next,
                            expected: role.actions,
                          });
                          await refresh();
                        });
                      }}
                    />
                    {label}
                  </label>
                ))}
              </div>
            </div>
          ))}
        </section>
        <section className={panel}>
          <h2 className="text-base font-semibold">制度引用</h2>
          <p className="text-muted-foreground">
            使用已启用的知识库，版本名称须与文档标题完全一致。执行时逐次检查有效期及知识库访问权。
          </p>
          {(
            [
              "dataset",
              "document",
              "edition",
              "valid_from",
              "valid_until",
            ] as const
          ).map((k, i) => (
            <label className="block space-y-1" key={k}>
              {
                [
                  "知识库编号",
                  "文档编号",
                  "版本名称",
                  "生效月份",
                  "失效月份（含）",
                ][i]
              }
              <input
                type={i >= 3 ? "month" : "text"}
                className={field}
                value={ref[k]}
                onChange={(e) => setRef({ ...ref, [k]: e.target.value })}
              />
            </label>
          ))}
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={!!ref.condition}
              onChange={(e) =>
                setRef({
                  ...ref,
                  condition: e.target.checked
                    ? {
                        asset_id: "",
                        clause: "",
                        op: "gt",
                        threshold: "",
                        unit: "",
                      }
                    : undefined,
                })
              }
            />
            设置条款复核条件
          </label>
          {ref.condition && (
            <div className="space-y-2">
              <input
                className={field}
                placeholder="条款原文定位，如第十条"
                value={ref.condition.clause}
                onChange={(e) =>
                  setRef({
                    ...ref,
                    condition: { ...ref.condition!, clause: e.target.value },
                  })
                }
              />
              <select
                className={field}
                value={ref.condition.asset_id}
                onChange={(e) => {
                  const a = data.assets.find((x) => x.id === e.target.value);
                  setRef({
                    ...ref,
                    condition: {
                      ...ref.condition!,
                      asset_id: e.target.value,
                      unit: a?.unit ?? "",
                    },
                  });
                }}
              >
                <option value="">选择已审核指标</option>
                {data.assets.map((a) => (
                  <option value={a.id} key={a.id + a.version}>
                    {a.name} · {a.unit}
                  </option>
                ))}
              </select>
              <select
                className={field}
                value={ref.condition.op}
                onChange={(e) =>
                  setRef({
                    ...ref,
                    condition: {
                      ...ref.condition!,
                      op: e.target.value as NonNullable<Ref["condition"]>["op"],
                    },
                  })
                }
              >
                <option value="gt">大于</option>
                <option value="ge">大于等于</option>
                <option value="lt">小于</option>
                <option value="le">小于等于</option>
              </select>
              <input
                className={field}
                placeholder="复核阈值"
                value={ref.condition.threshold}
                onChange={(e) =>
                  setRef({
                    ...ref,
                    condition: { ...ref.condition!, threshold: e.target.value },
                  })
                }
              />
              <p>
                只对同单位且可见的原始指标提示复核。请确认制度条款确有该口径和阈值。
              </p>
            </div>
          )}
          <label className="block space-y-1">
            适用公司编码（留空对应用全部公司适用）
            <input
              className={field}
              value={ref.companies.join("、")}
              onChange={(e) =>
                setRef({
                  ...ref,
                  companies: e.target.value
                    ? e.target.value.split(/[,，、]/)
                    : [],
                })
              }
            />
          </label>
          <Button
            variant="outline"
            disabled={
              busy ||
              ![
                ref.document,
                ref.dataset,
                ref.edition,
                ref.valid_from,
                ref.valid_until,
                ...Object.values(ref.condition ?? {}),
              ].every(Boolean)
            }
            onClick={() =>
              void run(async () => {
                await api(root + "/documents", ref);
                await refresh();
              })
            }
          >
            确认制度
          </Button>
          {data.documents.map((d) => (
            <div
              className="flex items-center justify-between gap-2"
              key={d.document + d.edition}
            >
              <span>
                {d.edition} · {d.valid_from} 至 {d.valid_until}
              </span>
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await api(root + "/documents?enabled=false", d);
                    await refresh();
                  })
                }
              >
                停用
              </Button>
            </div>
          ))}
        </section>
      </div>
    </div>
  );
}
