import type { MouseEvent } from "react";

import type { ChartSpec } from "./api";
const colors = [
  "#0b887f",
  "#3677b9",
  "#c58226",
  "#8a57b5",
  "#749329",
  "#ba4661",
  "#437985",
  "#bb923d",
];
const axisNumber = new Intl.NumberFormat("zh-CN", {
  notation: "compact",
  maximumFractionDigits: 2,
});

function makeAxis(values: number[], fixedMax?: number) {
  const min = Math.min(0, ...values);
  const max = fixedMax ?? Math.max(0, ...values);
  const span = max - min;
  return {
    at: (value: number) => 264 - ((value - min) * 234) / (span || 1),
    ticks:
      span === 0
        ? [0]
        : Array.from({ length: 5 }, (_, i) => min + (span * i) / 4),
  };
}

function revealEvidence(event: MouseEvent<HTMLAnchorElement | SVGAElement>) {
  if (
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  )
    return;
  const id = event.currentTarget.getAttribute("href")?.slice(1);
  const row = id && document.getElementById(id);
  if (!row) return;
  event.preventDefault();
  const reduceMotion = window.matchMedia?.(
    "(prefers-reduced-motion: reduce)",
  ).matches;
  row.focus({ preventScroll: true });
  row.scrollIntoView?.({
    behavior: reduceMotion ? "auto" : "smooth",
    block: "center",
  });
  row.animate?.(
    [
      { backgroundColor: "var(--accent)" },
      { backgroundColor: "var(--accent)" },
    ],
    { duration: 2000 },
  );
}

// 图表只做几何变换。提示、图例和精确金额均来自服务端同一份证据。
export function EvidenceChart({
  chart,
  evidencePrefix,
  inlineEvidence = false,
}: {
  chart: ChartSpec;
  evidencePrefix: string;
  inlineEvidence?: boolean;
}) {
  const { labels, series, kind } = chart;
  const stacked = kind === "stacked";
  const dual = kind === "dual" || kind === "pareto";
  const offsets = chart.offsets?.map(Number);
  const vals = series.map((s) => s.values.map(Number));
  const left = 76;
  const right = dual ? 720 : 770;
  const gap = (right - left) / Math.max(1, labels.length);
  const center = (index: number) => left + (index + 0.5) * gap;
  const primary = makeAxis(
    offsets
      ? [...offsets, ...offsets.map((v, i) => v + (vals[0]?.[i] ?? 0))]
      : stacked
        ? labels.map((_, i) => vals.reduce((a, b) => a + (b[i] ?? 0), 0))
        : dual
          ? (vals[0] ?? [])
          : vals.flat(),
  );
  const secondary = dual
    ? makeAxis(vals[1] ?? [], kind === "pareto" ? 100 : undefined)
    : undefined;
  const y = primary.at;

  const sum = vals[0]?.reduce((a, b) => a + b, 0) ?? 0;
  return (
    <figure className="space-y-3 rounded-xl border p-4">
      <figcaption className="font-medium">
        {chart.title} · {chart.unit}
      </figcaption>
      {kind === "pie" ? (
        <div className="flex flex-wrap items-center gap-4">
          <div
            className="size-44 rounded-full"
            style={{
              background:
                "conic-gradient(" +
                labels
                  .map((_, i) => {
                    const a =
                      (100 *
                        (vals[0]?.slice(0, i).reduce((x, y) => x + y, 0) ??
                          0)) /
                      sum;
                    const start = a + (100 * (vals[0]?.[i] ?? 0)) / sum;
                    return colors[i] + " " + a + "% " + start + "%";
                  })
                  .join(",") +
                ")",
            }}
          />
          <ul>
            {labels.map((label, i) => (
              <li key={i} style={{ color: colors[i] }}>
                {label} · {series[0]?.values[i]} {chart.unit}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="overflow-auto">
          <svg
            viewBox="0 0 800 320"
            className="w-full"
            style={{ minWidth: Math.max(450, labels.length * 60) }}
            role="group"
            aria-label={chart.title}
          >
            <line
              x1={left}
              x2={right}
              y1={y(0)}
              y2={y(0)}
              stroke="currentColor"
              strokeOpacity=".35"
            />
            {primary.ticks.map((value, i) => (
              <g key={i}>
                <line
                  x1={left}
                  x2={right}
                  y1={y(value)}
                  y2={y(value)}
                  stroke="currentColor"
                  strokeOpacity=".2"
                  strokeDasharray="3 3"
                />
                <text
                  x={left - 8}
                  y={y(value)}
                  textAnchor="end"
                  dominantBaseline="middle"
                  fontSize="11"
                  fill="currentColor"
                >
                  {axisNumber.format(value)} {chart.unit}
                </text>
              </g>
            ))}
            {secondary?.ticks.map((value, i) => (
              <text
                key={i}
                x={right + 9}
                y={secondary.at(value)}
                dominantBaseline="middle"
                fontSize="11"
                fill={colors[1]}
              >
                {axisNumber.format(value)}%
              </text>
            ))}
            {kind === "waterfall" &&
              offsets?.slice(0, -1).map((base, i) => {
                const end = y(base + (vals[0]?.[i] ?? 0));
                return (
                  <line
                    key={i}
                    x1={center(i) + gap * 0.37}
                    x2={center(i + 1) - gap * 0.37}
                    y1={end}
                    y2={end}
                    stroke="currentColor"
                    strokeOpacity=".55"
                    strokeDasharray="3 3"
                  />
                );
              })}
            {labels.map((v, i) => (
              <text
                key={i}
                x={center(i)}
                y={290}
                textAnchor="middle"
                fill="currentColor"
                fontSize={Math.min(13, gap / 6)}
              >
                {v.slice(0, 6)}
                <title>{v}</title>
              </text>
            ))}
            {series.map((s, j) => {
              const line = kind === "trend" || (dual && j === 1);
              const axis = j === 1 && secondary ? secondary.at : y;
              const color = colors[j];
              const points = s.values
                .map((v, i) => [center(i), axis(Number(v))].join(","))
                .join(" ");
              return (
                <g key={j}>
                  {line && (
                    <polyline
                      points={points}
                      stroke={color}
                      strokeWidth="3"
                      fill="none"
                    />
                  )}
                  {s.values.map((v, i) => {
                    const bottom =
                      offsets?.[i] ??
                      (stacked
                        ? vals.slice(0, j).reduce((a, b) => a + (b[i] ?? 0), 0)
                        : 0);
                    const width =
                      (0.74 * gap) / (dual || stacked ? 1 : series.length);
                    const tip = (
                      <title>
                        {s.ids[i]} · {s.name} · {labels[i]} · {v}{" "}
                        {dual && j === 1 ? "%" : chart.unit}
                      </title>
                    );
                    const point = line ? (
                      <circle
                        cx={center(i)}
                        cy={axis(Number(v))}
                        r="5"
                        fill={color}
                      >
                        {tip}
                      </circle>
                    ) : (
                      <rect
                        x={left + (i + 0.13) * gap + (stacked ? 0 : j * width)}
                        y={Math.min(axis(bottom), axis(bottom + Number(v)))}
                        width={width - 1}
                        height={Math.abs(
                          axis(bottom) - axis(bottom + Number(v)),
                        )}
                        fill={
                          kind === "waterfall" &&
                          (i === 0 || i === labels.length - 1)
                            ? "#287a9c"
                            : Number(v) < 0
                              ? "#b74751"
                              : color
                        }
                      >
                        {tip}
                      </rect>
                    );
                    return (
                      <a
                        key={i}
                        href={"#" + evidencePrefix + s.ids[i]}
                        aria-label={`查看证据 ${s.ids[i]} · ${labels[i]}`}
                        className="cursor-pointer"
                        onClick={revealEvidence}
                      >
                        {point}
                      </a>
                    );
                  })}
                </g>
              );
            })}
          </svg>
        </div>
      )}
      {kind !== "pie" && (
        <div className="flex flex-wrap gap-3 text-xs">
          {series.map((s, i) => (
            <span key={i} style={{ color: colors[i] }}>
              {s.name} · {dual && i === 1 ? "右轴 %" : chart.unit}
            </span>
          ))}
        </div>
      )}
      <details className="text-xs" open={inlineEvidence ? true : undefined}>
        <summary className="cursor-pointer">图表证据</summary>
        <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto">
          {series.flatMap((s, j) =>
            s.values.map((value, i) => (
              <li
                key={s.ids[i]}
                id={inlineEvidence ? evidencePrefix + s.ids[i] : undefined}
                className="target:bg-primary/10 scroll-mt-10"
                tabIndex={inlineEvidence ? -1 : undefined}
              >
                <a
                  href={"#" + evidencePrefix + s.ids[i]}
                  className="underline underline-offset-2"
                  onClick={revealEvidence}
                >
                  {s.ids[i]} · {labels[i]}
                </a>
                {" · " + s.name + " · " + value}
                {dual && j === 1 ? "%" : " " + chart.unit}
              </li>
            )),
          )}
        </ul>
      </details>
    </figure>
  );
}
