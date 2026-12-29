import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from "@/components/ui/empty";
import { applicationLink } from "@/core/organization/admin-links";

import { api, type Asset, type Choice, type RegistryData } from "./api";

type Props = { app: string; onRegistry: () => void };

function sourceKey(item: Choice | Asset) {
  return item.joint_id
    ? JSON.stringify([item.joint_id])
    : JSON.stringify([item.source_id, item.metric]);
}

function nextStep({ choices, history }: RegistryData) {
  if (!choices.length) return "setup";
  // 与同步接口一致，按发布来源找最高版本。停用不会触发补登记，变更单位需手工处理。
  const latest = new Map<string, Asset>();
  for (const item of history) {
    const key = sourceKey(item);
    if (item.version > (latest.get(key)?.version ?? 0)) latest.set(key, item);
  }
  return choices.some((choice) => {
    const prior = latest.get(sourceKey(choice));
    return !prior || (prior.stale && prior.unit === choice.unit);
  })
    ? "sync"
    : "review";
}

export function CatalogStart(props: Props) {
  return <RegistryGuide key={props.app} {...props} />;
}

function RegistryGuide({ app, onRegistry }: Props) {
  const [step, setStep] = useState<ReturnType<typeof nextStep> | "error">();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void api<RegistryData>(
      `/${encodeURIComponent(app)}/registry`,
      undefined,
      signal,
    )
      .then((data) => {
        if (!signal.aborted) setStep(nextStep(data));
      })
      .catch(() => {
        if (!signal.aborted) setStep("error");
      });
    return () => controller.abort();
  }, [app, attempt]);

  if (!step) return <p role="status">正在核对已发布指标…</p>;
  if (step === "error")
    return (
      <p role="alert">
        暂时无法核对指标目录。{" "}
        <Button
          variant="outline"
          onClick={() => {
            setStep(undefined);
            setAttempt((n) => n + 1);
          }}
        >
          重试
        </Button>
      </p>
    );

  return (
    <Empty className="bg-card gap-4 border border-solid md:p-6">
      <EmptyHeader className="max-w-lg">
        <EmptyTitle>
          {step === "setup"
            ? "当前应用暂无可登记的已发布指标"
            : step === "sync"
              ? "有已发布指标可同步到工坊"
              : "当前应用已有登记记录"}
        </EmptyTitle>
        <EmptyDescription>
          {step === "setup"
            ? "先连接数据源并选择业务表，再到指标中心定义、审核并发布指标。发布后回到工坊登记。"
            : step === "sync"
              ? "到资产管理核对来源，再选择「一键同步已发布指标」。同步后，获授权的作者可以用指标建稿。"
              : "到资产管理核对指标版本、单位、启用状态和创作角色。单位变化时需登记新资产。"}
        </EmptyDescription>
      </EmptyHeader>
      {step === "setup" ? (
        <div className="flex flex-wrap justify-center gap-2">
          <Button asChild>
            <Link href={applicationLink("sources", { app })}>去数据源</Link>
          </Button>
          <Button variant="outline" asChild>
            <Link href={applicationLink("metrics", { app })}>去指标中心</Link>
          </Button>
        </div>
      ) : (
        <Button onClick={onRegistry}>
          {step === "sync" ? "前往同步已发布指标" : "核对已登记资产"}
        </Button>
      )}
    </Empty>
  );
}
