import type { LiveAlert } from "@/lib/types";

import { Time } from "./Time";

export interface TickerState {
  latest: LiveAlert[];
  byLabel: Record<string, number>;
  total: number;
  recent: { at: number; count: number }[];
}

export const EMPTY_TICKER: TickerState = { latest: [], byLabel: {}, total: 0, recent: [] };
const RATE_WINDOW_MS = 5000;
const SHOWN = 20;

export function addBatch(
  state: TickerState,
  batch: { count_since_last: number; by_label: Record<string, number>; latest: LiveAlert[] },
  now: number,
): TickerState {
  const byLabel = { ...state.byLabel };
  for (const [label, count] of Object.entries(batch.by_label)) {
    byLabel[label] = (byLabel[label] ?? 0) + count;
  }
  return {
    latest: [...batch.latest, ...state.latest].slice(0, SHOWN),
    byLabel,
    total: state.total + batch.count_since_last,
    recent: [...state.recent, { at: now, count: batch.count_since_last }].filter(
      (r) => now - r.at < RATE_WINDOW_MS,
    ),
  };
}

export function AlertTicker({ state }: { state: TickerState }) {
  const perSecond = state.recent.reduce((sum, r) => sum + r.count, 0) / (RATE_WINDOW_MS / 1000);
  return (
    <section className="panel" aria-label="Live alerts">
      <h2 className="font-semibold">Live alerts</h2>
      <p className="my-2">
        <span className="text-3xl font-semibold" data-testid="alert-rate">
          {perSecond.toFixed(1)}
        </span>
        <span className="muted"> alerts per second · {state.total} since this page opened</span>
      </p>
      <p className="mb-2 flex flex-wrap gap-1">
        {Object.entries(state.byLabel)
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([label, count]) => (
            <span className="chip" key={label}>
              {label}: {count}
            </span>
          ))}
      </p>
      {state.latest.length === 0 ? (
        <p className="muted">Waiting for alerts…</p>
      ) : (
        <div className="overflow-x-auto">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Label</th>
                <th>Score</th>
                <th>Source → destination</th>
              </tr>
            </thead>
            <tbody>
              {state.latest.map((alert) => (
                <tr key={alert.event_id} data-testid="alert-row">
                  <td className="num">
                    <Time value={alert.ts} />
                  </td>
                  <td>{alert.label}</td>
                  <td className="num">{alert.score.toFixed(2)}</td>
                  <td>
                    {alert.src_ip ?? alert.host ?? "?"} → {alert.dst_ip ?? alert.host ?? "?"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
