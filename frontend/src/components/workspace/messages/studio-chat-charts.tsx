import { useId } from "react";
import { z } from "zod";

import { EvidenceChart } from "@/components/workspace/skill-studio/evidence-chart";

const value = z
  .string()
  .max(60)
  .refine((number) => number.trim() !== "" && Number.isFinite(Number(number)));
const charts = z
  .array(
    z
      .object({
        title: z.string().max(200),
        kind: z.enum([
          "bar",
          "pie",
          "trend",
          "diverging",
          "stacked",
          "dual",
          "pareto",
          "waterfall",
        ]),
        unit: z.string().max(120),
        labels: z.array(z.string()).min(1).max(80),
        offsets: z.array(value).max(80).optional(),
        series: z
          .array(
            z.object({
              name: z.string().max(200),
              ids: z.array(z.string().regex(/^s[1-6]\.[1-9]\d*$/)).max(80),
              values: z.array(value).max(80),
            }),
          )
          .min(1)
          .max(8),
      })
      .refine(
        (chart) =>
          chart.series.every(
            (set) =>
              set.ids.length === chart.labels.length &&
              set.values.length === chart.labels.length,
          ) &&
          (chart.kind !== "waterfall" ||
            chart.offsets?.length === chart.labels.length),
      ),
  )
  .max(18);

export function StudioChatCharts({ snapshot }: { snapshot: unknown }) {
  const prefix = useId();
  const result = charts.safeParse(snapshot);
  if (!result.success || result.data.length === 0) return null;
  return (
    <div className="mt-2 grid gap-2">
      {result.data.map((chart, index) => (
        <EvidenceChart
          key={index}
          chart={chart}
          evidencePrefix={prefix + index + "-"}
          inlineEvidence
        />
      ))}
    </div>
  );
}
