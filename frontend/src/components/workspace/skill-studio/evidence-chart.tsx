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

// 图表只做几何变换。提示、图例和精确金额均来自服务端同一份证据。
export function EvidenceChart({
  chart,
  evidencePrefix,
}: {
  chart: ChartSpec;
  evidencePrefix: string;
}) {
  const { labels, series, kind } = chart;
  const stacked = kind === "stacked";
  const dual = kind === "dual" || kind === "pareto";
  const offsets = chart.offsets?.map(Number);
  const vals = series.map((s) => s.values.map(Number));
  const scale = (arr: number[]) => {
    const low = Math.min(0, ...arr),
      high = Math.max(0, ...arr);
    return (v: number) => 264 - ((v - low) * 234) / (high - low || 1);
  };
  const y = scale(
    offsets
      ? [...offsets, ...offsets.map((v, i) => v + (vals[0]?.[i] ?? 0))]
      : stacked
        ? labels.map((_, i) => vals.reduce((a, b) => a + (b[i] ?? 0), 0))
        : dual
          ? (vals[0] ?? [])
          : vals.flat(),
  );
  const gap = 720 / labels.length;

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
            role="img"
            aria-label={chart.title}
          >
            <line
              x1={40}
              x2={760}
              y1={y(0)}
              y2={y(0)}
              stroke="currentColor"
              strokeOpacity=".35"
            />
            {labels.map((v, i) => (
              <text
                key={i}
                x={40 + (i + 0.5) * gap}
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
              const axis = dual && j === 1 ? scale(vals[j] ?? []) : y;
              const color = colors[j];
              const points = s.values
                .map((v, i) =>
                  [40 + (i + 0.5) * gap, axis(Number(v))].join(","),
                )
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
                    return line ? (
                      <circle
                        key={i}
                        cx={40 + (i + 0.5) * gap}
                        cy={axis(Number(v))}
                        r="5"
                        fill={color}
                      >
                        {tip}
                      </circle>
                    ) : (
                      <rect
                        key={i}
                        x={40 + (i + 0.13) * gap + (stacked ? 0 : j * width)}
                        y={Math.min(axis(bottom), axis(bottom + Number(v)))}
                        width={width - 1}
                        height={Math.abs(
                          axis(bottom) - axis(bottom + Number(v)),
                        )}
                        fill={Number(v) < 0 ? "#b74751" : color}
                      >
                        {tip}
                      </rect>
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
      <details className="text-xs">
        <summary className="cursor-pointer">图表证据</summary>
        <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto">
          {series.flatMap((s, j) =>
            s.values.map((value, i) => (
              <li key={s.ids[i]}>
                <a
                  href={"#" + evidencePrefix + s.ids[i]}
                  className="underline underline-offset-2"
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
