import Link from "next/link";

import type { IncidentSummary } from "@/lib/types";

import { AttackChips } from "./AttackChips";
import { SeverityBadge } from "./SeverityBadge";
import { Time } from "./Time";

export interface Filters {
  severity: string;
  status: string;
}

const SEVERITIES = ["low", "medium", "high", "critical"];
const STATUSES = [
  "queued",
  "running",
  "waiting_llm",
  "awaiting_approval",
  "done",
  "degraded",
  "cached",
  "failed",
];

interface Props {
  items: IncidentSummary[] | null;
  error: string;
  filters: Filters;
  onFilters: (filters: Filters) => void;
  onMore: (() => void) | null;
}

export function IncidentList({ items, error, filters, onFilters, onMore }: Props) {
  const select = (name: keyof Filters, options: string[]) => (
    <label className="text-sm">
      {name}{" "}
      <select
        className="field"
        value={filters[name]}
        onChange={(event) => onFilters({ ...filters, [name]: event.target.value })}
      >
        <option value="">all</option>
        {options.map((value) => (
          <option key={value}>{value}</option>
        ))}
      </select>
    </label>
  );
  return (
    <section className="panel" aria-label="Incidents">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">Incidents</h2>
        <div className="flex gap-3">
          {select("severity", SEVERITIES)}
          {select("status", STATUSES)}
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      {items === null ? (
        <p className="muted">Loading…</p>
      ) : items.length === 0 ? (
        <p className="muted">No incident matches.</p>
      ) : (
        <ul>
          {items.map((item) => (
            <li
              key={item.incident_id}
              className="border-b py-2"
              style={{ borderColor: "var(--line)" }}
              data-testid="incident-row"
              data-key={item.key_value}
              data-status={item.status}
            >
              <div className="flex flex-wrap items-center gap-2">
                <SeverityBadge severity={item.severity} />
                <Link href={`/incidents/${item.incident_id}`} className="font-medium">
                  {item.key_value}
                </Link>
                <span className="chip">{item.status.replaceAll("_", " ")}</span>
                {item.verdict && <span className="chip">{item.verdict}</span>}
              </div>
              <div className="muted mt-1 flex flex-wrap items-center gap-2 text-sm">
                <span>{item.alert_count} alerts</span>
                <Time value={item.last_seen} date />
                <AttackChips techniques={item.techniques} />
              </div>
            </li>
          ))}
        </ul>
      )}
      {onMore && (
        <button className="button mt-2" onClick={onMore}>
          Show more
        </button>
      )}
    </section>
  );
}
