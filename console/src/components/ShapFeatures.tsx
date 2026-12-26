"use client";

import { useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import type { Alert } from "@/lib/types";

export function ShapFeatures({ alerts }: { alerts: Alert[] }) {
  const explained = alerts.filter((a) => a.top_features.length > 0);
  const [chosen, setChosen] = useState("");
  const alert = explained.find((a) => a.event_id === chosen) ?? explained[0];
  if (!alert) return <p className="muted">No explanation was stored for these alerts.</p>;
  const rows = alert.top_features.map((f) => ({
    name: f.name,
    contribution: f.contribution,
    value: f.value,
  }));
  return (
    <figure>
      <label className="mb-2 block text-sm">
        Alert{" "}
        <select
          className="field max-w-full"
          value={alert.event_id}
          onChange={(event) => setChosen(event.target.value)}
        >
          {explained.map((a) => (
            <option key={a.event_id} value={a.event_id}>
              {new Date(a.ts).toLocaleTimeString()} · {a.label} · {a.score.toFixed(2)}
            </option>
          ))}
        </select>
      </label>
      <figcaption className="muted mb-2 text-sm">
        SHAP contribution of each top feature: <span style={{ color: "var(--ink)" }}>right</span> of
        zero raises the score, left lowers it.
      </figcaption>
      <ResponsiveContainer width="100%" height={40 + rows.length * 28}>
        <BarChart data={rows} layout="vertical">
          <CartesianGrid horizontal={false} stroke="var(--grid)" />
          <XAxis type="number" tick={{ fill: "var(--ink-2)", fontSize: 12 }} stroke="var(--axis)" />
          <YAxis
            type="category"
            dataKey="name"
            width={160}
            tick={{ fill: "var(--ink-2)", fontSize: 12 }}
            stroke="var(--axis)"
          />
          <ReferenceLine x={0} stroke="var(--axis)" />
          <Tooltip
            cursor={{ fill: "var(--line)" }}
            contentStyle={{ background: "var(--surface)", borderColor: "var(--axis)" }}
            itemStyle={{ color: "var(--ink)" }}
            labelStyle={{ color: "var(--ink-2)" }}
          />
          <Bar
            dataKey="contribution"
            radius={[0, 4, 4, 0]}
            maxBarSize={20}
            isAnimationActive={false}
          >
            {rows.map((row) => (
              <Cell key={row.name} fill={row.contribution >= 0 ? "var(--toward)" : "var(--away)"} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      <details className="mt-2 text-sm">
        <summary>Show as a table</summary>
        <table>
          <thead>
            <tr>
              <th>Feature</th>
              <th>Value</th>
              <th>Contribution</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.name}>
                <td>{row.name}</td>
                <td className="num">{String(row.value ?? "—")}</td>
                <td className="num">{row.contribution.toFixed(4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
