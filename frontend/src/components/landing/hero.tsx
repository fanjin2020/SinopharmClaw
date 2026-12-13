import {
  ArrowRight,
  ChartNoAxesCombined,
  Files,
  MessagesSquare,
} from "lucide-react";
import Image from "next/image";
import Link from "next/link";

export function Hero() {
  return (
    <main className="relative isolate mx-auto max-w-7xl px-6 pb-10 md:px-10">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-y-0 -right-[30%] -z-10 w-[120%] bg-[radial-gradient(ellipse_at_64%_42%,#157a835e,transparent_56%)]"
      />
      <section className="grid min-h-[min(74dvh,760px)] items-center gap-5 py-8 lg:grid-cols-[1.1fr_1fr] lg:py-14">
        <div className="order-2 space-y-6 text-center lg:order-1 lg:text-left">
          <div className="flex items-center justify-center gap-3 text-sm font-medium tracking-[.18em] text-teal-200 lg:justify-start">
            <span className="h-px w-9 bg-teal-300" />
            企业智能工作台
          </div>
          <h1 className="text-[clamp(3.6rem,7.6vw,6.8rem)] leading-[1.14] font-bold tracking-tight">
            国药云智
          </h1>
          <h2 className="text-xl font-medium text-slate-100 sm:text-3xl">
            从一个问题，到一份智能报告
          </h2>
          <p className="mx-auto max-w-lg text-base leading-8 text-slate-300 lg:mx-0">
            国药云智可以搜索网络、分析数据、编写代码和制作图表。它能结合对话记忆、专业技能和多个智能体，在授权范围内完成资料检索、统计分析和报告编制。
          </p>
          <div className="flex items-center justify-center gap-6 pt-2 lg:justify-start">
            <Link
              className="inline-flex min-h-12 items-center gap-4 rounded-full bg-teal-300 px-6 font-semibold text-slate-950 transition hover:bg-teal-200"
              href="/workspace"
            >
              进入工作台
              <ArrowRight className="size-5" />
            </Link>
            <Link
              className="text-sm text-slate-200 underline-offset-4 hover:underline"
              href="/zh/docs"
            >
              使用文档
            </Link>
          </div>
        </div>
        <div className="relative order-1 mx-auto flex aspect-square w-[min(64vw,340px)] items-center justify-center lg:order-2 lg:w-full">
          <div
            aria-hidden
            className="absolute inset-[1%] rounded-full border border-teal-100/20"
          />
          <div
            aria-hidden
            className="absolute inset-[7%] rounded-full border border-dashed border-teal-100/25"
          />
          <div
            aria-hidden
            className="absolute inset-[13%] rounded-full bg-linear-to-br from-teal-100 via-cyan-300 to-cyan-600 shadow-[0_0_100px_#48e4d534]"
          />
          <div
            aria-hidden
            className="absolute top-[9%] left-[21%] size-4 rounded-full bg-teal-200 shadow-[0_0_24px_#5eead4]"
          />
          <Image
            priority
            unoptimized
            width={512}
            height={512}
            src="/images/gorilla.svg"
            alt="国药云智的眼镜大猩猩"
            className="relative w-[86%] -rotate-6 drop-shadow-[0_26px_24px_#03142766] transition-transform duration-500 motion-safe:hover:rotate-0"
          />
        </div>
      </section>
      <section
        aria-label="工作台功能"
        className="grid gap-6 border-t border-white/15 py-7 sm:grid-cols-3"
      >
        {(
          [
            [MessagesSquare, "智能问答", "查询本人信息，延续同一话题"],
            [ChartNoAxesCombined, "数据分析", "按公司、部门和时间比较关键指标"],
            [Files, "报告生成", "汇总统计结果，导出图表与文档"],
          ] as const
        ).map(([Icon, title, detail]) => (
          <div className="flex items-start gap-4" key={title}>
            <Icon className="mt-1 size-6 shrink-0 text-teal-200" />
            <div>
              <h3 className="font-medium">{title}</h3>
              <p className="mt-1 text-sm leading-6 text-slate-400">{detail}</p>
            </div>
          </div>
        ))}
      </section>
    </main>
  );
}
