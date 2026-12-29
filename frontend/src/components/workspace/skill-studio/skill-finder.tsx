import { Search } from "lucide-react";

import { Button } from "@/components/ui/button";

import type { Entry, Published } from "./api";
import { field, panel } from "./fields";
import { StudioWalkthrough } from "./studio-walkthrough";

type Skill = Pick<
  Published,
  "id" | "title" | "purpose" | "agent_id" | "agent_name" | "revision"
> & {
  app_id: string;
  asset_view?: string;
  last_used_at?: string | null;
  automatic?: boolean;
  auto_ready?: boolean;
};
type Resume = { app_id: string; id: string; title: string; revision: number };
export type Home = { skills: Skill[]; drafts: Resume[]; author_apps: string[] };
export type Target =
  | { kind: "skill"; skill: Skill }
  | { kind: "draft"; draft: Resume }
  | { kind: "create"; request: string };

const normalize = (s: string) => s.normalize("NFKC").trim().toLowerCase();
const segmenter = new Intl.Segmenter("zh-CN", { granularity: "word" });

// 沿用调度目录经授权的名称、业务任务和指标词。部分词面相符只能作为线索。
function search(skills: Skill[], value: string) {
  const original = normalize(value);
  const query = original
    .replace(/^(?:请|帮我|我想|我要|查看|查询|看一下|看|查一下|查)+/u, "")
    .replace(/[。？?！!]+$/u, "");
  const words = [...segmenter.segment(query)]
    .filter(
      ({ segment, isWordLike }) =>
        isWordLike &&
        segment.length >= 2 &&
        !/^(?:公司|部门|统计|上月|本月|同比|环比|月份|排名|查看|\d+)$/.test(
          segment,
        ),
    )
    .map(({ segment }) => segment);
  return skills
    .flatMap((skill) => {
      if (!original) return [{ skill, reason: "", score: 0 }];
      const title = normalize(skill.title);
      const task = normalize(skill.purpose ?? "");
      const sameName = original === title || (!!query && query === title);
      if (sameName || original === task || (!!query && query === task))
        return [
          {
            skill,
            reason: sameName ? "名称一致" : "业务任务一致",
            score: 4,
          },
        ];
      if (query.length < 2) return [];
      const terms = (skill.asset_view ?? "")
        .split(/\s+/)
        .filter((term) => term.length >= 2);
      const asset = terms.find((term) => query.includes(normalize(term)));
      if (asset)
        return [{ skill, reason: "指标口径含“" + asset + "”", score: 3 }];
      const text = [title, task, ...terms.map(normalize)];
      const hit = [query, ...words].find((word) =>
        text.some((term) => term.includes(word)),
      );
      if (hit)
        return [
          {
            skill,
            reason:
              (title.includes(hit) || task.includes(hit)
                ? "名称或任务"
                : "指标口径") +
              "含“" +
              hit +
              "”",
            score: 2,
          },
        ];
      if (normalize(skill.agent_name ?? "").includes(query))
        return [{ skill, reason: "智能体名称相符", score: 1 }];
      return [];
    })
    .sort((a, b) => b.score - a.score);
}

export function SkillFinder({
  home,
  apps,
  query,
  onQuery,
  onOpen,
  busy = false,
  resumeEditing,
}: {
  home: Home;
  apps: Entry[];
  query: string;
  onQuery: (value: string) => void;
  onOpen: (app: string, target: Target) => void;
  busy?: boolean;
  resumeEditing?: () => void;
}) {
  const names = new Map(apps.map((a) => [a.id, a.name]));
  const skills = home.skills.filter((s) => names.has(s.app_id));
  const authors = apps.filter((a) => home.author_apps.includes(a.id));
  const drafts = home.drafts.filter((d) => names.has(d.app_id)).slice(0, 3);
  const matches = query.length > 1000 ? [] : search(skills, query);
  const exact = matches.some((m) => m.score === 4);
  const recent = query.trim()
    ? []
    : skills
        .filter((s) => s.last_used_at)
        .sort((a, b) =>
          (b.last_used_at ?? "").localeCompare(a.last_used_at ?? ""),
        )
        .slice(0, 3);
  const appLabel = (id: string) =>
    apps.length > 1 ? names.get(id) + " · " : "";
  const open = (skill: Skill) => onOpen(skill.app_id, { kind: "skill", skill });
  const key = (skill: Skill) =>
    JSON.stringify([skill.app_id, skill.agent_id, skill.id]);
  return (
    <>
      <section className={panel}>
        <label className="block space-y-2">
          <span className="font-semibold">你这次想看什么？</span>
          <span className="relative block">
            <Search className="text-muted-foreground absolute top-3 left-3 size-4" />
            <input
              type="search"
              className={field + " pl-10"}
              placeholder="输入业务任务、指标或技能名称…"
              value={query}
              onChange={(e) => onQuery(e.target.value)}
            />
          </span>
        </label>
        {query.length > 1000 && (
          <p role="alert">需求过长，请精简到 1000 字以内。</p>
        )}
        {!!recent.length && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span>最近使用</span>
            {recent.map((skill) => (
              <Button
                key={key(skill)}
                variant="secondary"
                size="sm"
                disabled={busy}
                onClick={() => open(skill)}
              >
                {appLabel(skill.app_id)}
                {skill.title} · {skill.agent_name}
              </Button>
            ))}
          </div>
        )}
        {resumeEditing ? (
          <Button variant="outline" onClick={resumeEditing}>
            继续当前编辑
          </Button>
        ) : (
          !!drafts.length && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span>继续草稿</span>
              {drafts.map((d) => (
                <Button
                  key={d.app_id + "/" + d.id}
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => onOpen(d.app_id, { kind: "draft", draft: d })}
                >
                  {appLabel(d.app_id)}
                  {d.title} · 修订 {d.revision}
                </Button>
              ))}
            </div>
          )
        )}
        <h2 className="font-medium" aria-live="polite">
          {!skills.length
            ? "当前没有可执行的已发布技能"
            : !query.trim()
              ? "可执行技能 · " + skills.length
              : exact
                ? "已有技能可直接用"
                : matches.length
                  ? "相近技能，请核对口径"
                  : "当前可用目录中没有匹配的技能"}
        </h2>
        {!!matches.length && (
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {matches.map(({ skill, reason, score }) => (
              <button
                key={key(skill)}
                type="button"
                disabled={busy}
                className="hover:bg-muted focus-visible:ring-ring flex min-w-0 flex-col gap-1 rounded-lg border p-4 text-left text-sm break-words focus-visible:ring-2"
                onClick={() => open(skill)}
              >
                <strong>{skill.title}</strong>
                <span>{skill.purpose}</span>
                <span className="text-muted-foreground">
                  {appLabel(skill.app_id)}
                  {skill.agent_name} · V{skill.revision}
                  {skill.automatic != null &&
                    (skill.auto_ready === false && skill.automatic
                      ? " · 可手选，自动匹配条件未满足"
                      : skill.automatic
                        ? " · 自动 / 手选"
                        : " · 手选")}
                </span>
                {reason && (
                  <span className="font-medium">
                    {score < 4 && "相近 · "}
                    {reason}
                  </span>
                )}
              </button>
            ))}
          </div>
        )}
        {!matches.length && (
          <p className="text-muted-foreground text-sm">
            {skills.length
              ? "试试更短的任务名称或指标关键词。"
              : "可切换应用或请管理员核对发布状态、智能体和指标权限。"}
          </p>
        )}
        {!exact && !!query.trim() && !!authors.length && !resumeEditing && (
          <div className="flex flex-wrap items-center gap-2">
            {authors.map((a) => (
              <Button
                key={a.id}
                variant="outline"
                disabled={busy || query.length > 1000}
                onClick={() => onOpen(a.id, { kind: "create", request: query })}
              >
                {appLabel(a.id)}用此需求新建草稿
              </Button>
            ))}
          </div>
        )}
      </section>
      {!skills.length && <StudioWalkthrough />}
    </>
  );
}
