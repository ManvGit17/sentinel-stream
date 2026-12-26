"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { addBatch, AlertTicker, EMPTY_TICKER } from "@/components/AlertTicker";
import { DemoBanner } from "@/components/DemoBanner";
import { Header, useMe } from "@/components/Header";
import { IncidentList, type Filters } from "@/components/IncidentList";
import { api } from "@/lib/api";
import { useStream } from "@/lib/stream";
import type { AlertBatch, IncidentPage, IncidentSummary } from "@/lib/types";

const PAGE = 25;
const REFRESH_MS = 500;

export default function Dashboard() {
  const me = useMe();
  const [ticker, setTicker] = useState(EMPTY_TICKER);
  const [filters, setFilters] = useState<Filters>({ severity: "", status: "" });
  const [items, setItems] = useState<IncidentSummary[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const [error, setError] = useState("");
  const pending = useRef<ReturnType<typeof setTimeout>>(undefined);

  const load = useCallback(() => {
    const query = new URLSearchParams({ limit: String(limit) });
    if (filters.severity) query.set("severity", filters.severity);
    if (filters.status) query.set("status", filters.status);
    api<IncidentPage>(`/incidents?${query}`)
      .then((page) => {
        setItems(page.items);
        setCursor(page.next_cursor);
        setError("");
      })
      .catch((cause: Error) => setError(cause.message));
  }, [filters, limit]);

  useEffect(load, [load]);

  // Several events in a burst cause one refetch.
  const later = useCallback(() => {
    clearTimeout(pending.current);
    pending.current = setTimeout(load, REFRESH_MS);
  }, [load]);

  useStream((name, data) => {
    if (name === "alerts") {
      setTicker((state) => addBatch(state, data as AlertBatch, Date.now()));
    } else if (name === "incident" || name === "incident_status" || name === "report") {
      later();
    }
  }, load);

  return (
    <main className="mx-auto max-w-7xl p-4">
      <Header me={me} />
      <DemoBanner />
      <div className="grid gap-4 lg:grid-cols-2">
        <AlertTicker state={ticker} />
        <IncidentList
          items={items}
          error={error}
          filters={filters}
          onFilters={setFilters}
          onMore={cursor && limit < 100 ? () => setLimit((n) => Math.min(100, n + PAGE)) : null}
        />
      </div>
    </main>
  );
}
