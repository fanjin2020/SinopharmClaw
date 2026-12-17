"""计划只携带授权标识和依赖，禁止模型写入 SQL、URL、提示词和任何待转发的原文。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EXTERNAL = {"web_reference", "external_api"}


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    step_id: str = Field(pattern=r"^s[1-6]$")
    target: str = Field(min_length=1, max_length=364)
    source_kind: Literal["database", "api", "joint_metric", "web_reference", "external_api", "skill"]
    source_id: str = Field(default="", max_length=128)
    depends_on: list[str] = Field(default_factory=list, max_length=5)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mode: Literal["single", "multi_app_parallel", "multi_app_dag", "clarify", "general"]
    steps: list[Step] = Field(max_length=6)

    @model_validator(mode="after")
    def shape(self):
        nodes = {s.step_id: s for s in self.steps}
        if len(nodes) != len(self.steps):
            raise ValueError("步骤编号不能重复")
        required = "general" if not nodes else "single" if len(nodes) == 1 else "multi_app_dag" if any(s.depends_on for s in self.steps) else "multi_app_parallel"
        if self.mode != required and not (not nodes and self.mode == "clarify"):
            raise ValueError("调度模式与步骤不一致")
        if len({(s.target, s.source_id) for s in self.steps}) != len(nodes):
            raise ValueError("不允许重复执行同一目标和来源")
        for s in self.steps:
            if len(set(s.depends_on)) != len(s.depends_on) or not nodes.keys() >= set(s.depends_on):
                raise ValueError("依赖不存在或重复")
            if any(s.source_kind in EXTERNAL or nodes[k].source_kind in EXTERNAL for k in s.depends_on):
                raise ValueError("外部引用必须独立执行")
            if s.source_kind == "joint_metric" and len(nodes) > 1:
                raise ValueError("联合指标必须由联合分析服务独立处理")
        list(self.layers())
        return self

    def layers(self):
        done = set()
        while len(done) < len(self.steps):
            ready = [s for s in self.steps if s.step_id not in done and set(s.depends_on) <= done]
            if not ready:
                raise ValueError("计划存在循环依赖")
            yield ready
            done.update(s.step_id for s in ready)


def targets(agents):
    return {f"{a.app}::{a.id}::{skill}": (a, skill) for a in agents for skill in ("", *sorted(a.skills)) if all("::" not in k for k in (a.app, a.id, skill))}


def build_constrained_dag_schema(agents):
    allowed = targets(agents)
    if not allowed:
        raise ValueError("当前目录没有可调度目标")
    schema = Plan.model_json_schema()
    fields = schema["$defs"]["Step"]["properties"]
    schema["$defs"]["Step"]["required"] = list(fields)
    fields["source_id"].pop("default", None)
    fields["target"]["enum"] = sorted(allowed)
    fields["source_id"]["enum"] = sorted({"", *(k for a in agents for k in a.source_kinds)})
    # 联合指标在进入模型前由服务端锁定，模型不能生成或改变其组成。
    fields["source_kind"]["enum"] = sorted({"skill", *(k for a in agents for k in a.source_kinds.values())})
    return schema


def validate(plan, agents, *, executable=False):
    """枚举只减少解码错误，目标和来源归属的组合仍以当前授权为准。"""
    allowed = targets(agents)
    if any(a.joint_blocked for a in agents):
        raise ValueError("联合指标未通过授权校验")
    for s in plan.steps:
        if s.target not in allowed:
            raise ValueError("目标未授权")
        a, skill = allowed[s.target]
        if executable and not skill:
            raise ValueError("未绑定执行技能")
        if s.source_kind == "skill":
            ok = not s.source_id
        elif s.source_kind == "joint_metric":
            ok = bool(s.source_id and s.source_id in a.joints and not executable)
        else:
            ok = bool(s.source_id and s.source_id in a.sources and a.source_kinds.get(s.source_id) == s.source_kind)
        if not ok:
            raise ValueError("来源不匹配")
    return plan


def from_choice(choice, agents, text=""):
    if choice.state not in {"agent", "skill", "multi_task"}:
        return Plan(mode="general" if choice.state == "general" else "clarify", steps=[])
    steps = []
    for i, row in enumerate(choice.tasks or [dict(agent=choice.agent, app=choice.app, skill=choice.skill, sources=choice.sources)], 1):
        a = next(a for a in agents if a.id == row["agent"] and a.app == row["app"])
        sources = row.get("sources", [])
        joint = next((k for k in a.joints if k in text), "")
        sid = sources[0] if len(sources) == 1 and sources[0] in a.source_kinds else ""
        steps.append(
            Step(step_id=f"s{i}", target=f"{a.app}::{a.id}::{row['skill']}", source_id=joint or sid, source_kind="joint_metric" if joint else a.source_kinds.get(sid, "skill"), depends_on=[f"s{i - 1}"] if choice.sequential and i > 1 else [])
        )
    return validate(Plan(mode="single" if len(steps) == 1 else "multi_app_dag" if choice.sequential else "multi_app_parallel", steps=steps), agents)
