"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { Alert } from "@/lib/types";

// A colour belongs to a label, not to its rank, so a filter or a new class never repaints.
const FIXED: Record<string, number> = {
  PortScan: 1,
  "SSH-Patator": 2,
  "FTP-Patator": 3,
  anomaly: 4,
  "DoS Hulk": 5,
  DDoS: 6,
  WebAttack: 7,
  Botnet: 8,
};
const OTHER = "Other";
const BUCKETS = 40;

function seriesOf(labels: string[]): { name: string; color: string }[] {
  const taken = new Set(labels.map((label) => FIXED[label]).filter(Boolean));
  const free = [1, 2, 3, 4, 5, 6, 7, 8].filter((slot) => !taken.has(slot));
  const series: { name: string; color: string }[] = [];
  let other = false;
  for (const label of [...labels].sort()) {
    const slot = FIXED[label] ?? free.shift();
    if (slot) series.push({ name: label, color: `var(--series-${slot})` });
    else other = true;
  }
  if (other) series.push({ name: OTHER, color: "var(--axis)" });
  return series;
}

function bucketed(alerts: Alert[], names: Set<string>) {
  const times = alerts.map((a) => Date.parse(a.ts));
  const start = Math.min(...times);
  const width = Math.max(1000, Math.ceil((Math.max(...times) - start + 1) / BUCKETS / 1000) * 1000);
  const rows = new Map<number, Record<string, number>>();
  for (let at = start; at <= Math.max(...times); at += width) rows.set(at, {});
  alerts.forEach((alert, i) => {
    const at = start + Math.floor((times[i] - start) / width) * width;
    const row = rows.get(at) ?? {};
    const name = names.has(alert.label) ? alert.label : OTHER;
    row[name] = (row[name] ?? 0) + 1;
    rows.set(at, row);
  });
  return {
    width,
    rows: [...rows.entries()].map(([at, counts]) => ({
      at: new Date(at).toLocaleTimeString(),
      ...counts,
    })),
  };
}

export function Timeline({ alerts }: { alerts: Alert[] }) {
  if (alerts.length === 0) return <p className="muted">No alerts stored for this incident.</p>;
  const series = seriesOf([...new Set(alerts.map((a) => a.label))]);
  const { rows, width } = bucketed(alerts, new Set(series.map((s) => s.name)));
  return (
    <figure>
      <figcaption className="muted mb-2 text-sm">
        Alerts per {width / 1000} s interval, by label
      </figcaption>
      {series.length > 1 && (
        <ul className="mb-2 flex flex-wrap gap-3 text-sm">
          {series.map((s) => (
            <li key={s.name} className="flex items-center gap-1">
              <span aria-hidden className="inline-block h-3 w-3" style={{ background: s.color }} />
              {s.name}
            </li>
          ))}
        </ul>
      )}
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={rows}>
          <CartesianGrid vertical={false} stroke="var(--grid)" />
          <XAxis dataKey="at" tick={{ fill: "var(--ink-2)", fontSize: 12 }} stroke="var(--axis)" />
          <YAxis
            allowDecimals={false}
            width={36}
            tick={{ fill: "var(--ink-2)", fontSize: 12 }}
            stroke="var(--axis)"
          />
          <Tooltip
            cursor={{ fill: "var(--line)" }}
            contentStyle={{ background: "var(--surface)", borderColor: "var(--axis)" }}
            itemStyle={{ color: "var(--ink)" }}
            labelStyle={{ color: "var(--ink-2)" }}
          />
          {series.map((s) => (
            <Bar
              key={s.name}
              dataKey={s.name}
              stackId="label"
              fill={s.color}
              stroke="var(--surface)"
              strokeWidth={1}
              maxBarSize={24}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
      <details className="mt-2 text-sm">
        <summary>Show as a table</summary>
        <table>
          <thead>
            <tr>
              <th>Interval from</th>
              {series.map((s) => (
                <th key={s.name}>{s.name}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.at}>
                <td>{row.at}</td>
                {series.map((s) => (
                  <td className="num" key={s.name}>
                    {(row as Record<string, number | string>)[s.name] ?? 0}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
