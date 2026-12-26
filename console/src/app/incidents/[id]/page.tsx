"use client";

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type ReactNode } from "react";

import { AgentSteps } from "@/components/AgentSteps";
import { AttackChips } from "@/components/AttackChips";
import { DemoBanner } from "@/components/DemoBanner";
import { FollowupChat } from "@/components/FollowupChat";
import { Header, useMe } from "@/components/Header";
import { Proposals } from "@/components/Proposals";
import { ReportView } from "@/components/ReportView";
import { SeverityBadge } from "@/components/SeverityBadge";
import { ShapFeatures } from "@/components/ShapFeatures";
import { Time } from "@/components/Time";
import { Timeline } from "@/components/Timeline";
import { api } from "@/lib/api";
import { useStream } from "@/lib/stream";
import type { Alert, IncidentDetail } from "@/lib/types";

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="panel" aria-label={title}>
      <h2 className="mb-2 font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export default function Incident() {
  const { id } = useParams<{ id: string }>();
  const me = useMe();
  const [detail, setDetail] = useState<IncidentDetail | null>(null);
  const [error, setError] = useState("");
  const [alerts, setAlerts] = useState<Alert[] | null>(null);
  const [alertsError, setAlertsError] = useState("");

  const load = useCallback(() => {
    api<IncidentDetail>(`/incidents/${encodeURIComponent(id)}`)
      .then((value) => {
        setDetail(value);
        setError("");
      })
      .catch((cause: Error) => setError(cause.message));
  }, [id]);

  const revision = detail?.summary.revision;
  useEffect(load, [load]);
  useEffect(() => {
    api<Alert[]>(`/incidents/${encodeURIComponent(id)}/alerts`)
      .then((value) => {
        setAlerts(value);
        setAlertsError("");
      })
      .catch((cause: Error) => setAlertsError(cause.message));
  }, [id, revision]);

  useStream((name, data) => {
    if (name !== "alerts" && (data as { incident_id?: string }).incident_id === id) load();
  }, load);

  if (!detail) {
    return (
      <main className="mx-auto max-w-5xl p-4">
        <Header me={me} />
        {error ? <p role="alert">{error}</p> : <p className="muted">Loading…</p>}
      </main>
    );
  }
  const { summary, report } = detail;
  const chart = (content: (value: Alert[]) => ReactNode) =>
    alertsError ? (
      <p role="alert">{alertsError}</p>
    ) : alerts === null ? (
      <p className="muted">Loading…</p>
    ) : (
      content(alerts)
    );
  return (
    <main className="mx-auto max-w-5xl p-4">
      <Header me={me} />
      <DemoBanner />
      <div className="panel mb-4">
        <div className="flex flex-wrap items-center gap-2">
          <SeverityBadge severity={summary.severity} />
          <h2 className="text-lg font-semibold">
            {summary.key_type} {summary.key_value}
          </h2>
          <span className="chip" data-testid="incident-status">
            {summary.status.replaceAll("_", " ")}
          </span>
          {summary.degraded && <span className="chip">degraded</span>}
          {summary.cached_from && <span className="chip">from the verdict cache</span>}
          {detail.langfuse_url && (
            <a href={detail.langfuse_url} target="_blank" rel="noopener noreferrer">
              Trace in Langfuse
            </a>
          )}
        </div>
        <p className="muted mt-1 text-sm">
          {summary.alert_count} alerts, <Time value={summary.first_seen} date /> to{" "}
          <Time value={summary.last_seen} date /> · revision {summary.revision}
        </p>
        <div className="mt-2">
          <AttackChips techniques={summary.techniques} />
        </div>
        {error && <p role="alert">{error}</p>}
      </div>
      <div className="flex flex-col gap-4">
        <Panel title="Proposed actions">
          <Proposals
            incidentId={id}
            proposals={detail.proposals}
            decisions={detail.decisions}
            audit={detail.audit}
            me={me}
            onChange={load}
          />
        </Panel>
        <Panel title="Report">
          <ReportView report={report} />
        </Panel>
        <Panel title="Timeline">
          {chart((value) => (
            <Timeline alerts={value} />
          ))}
        </Panel>
        <Panel title="Why the model flagged it">
          {chart((value) => (
            <ShapFeatures alerts={value} />
          ))}
        </Panel>
        <Panel title="Agent steps">
          <AgentSteps steps={detail.steps} />
        </Panel>
        <Panel title="Ask about this incident">
          <FollowupChat incidentId={id} followups={detail.followups} onChange={load} />
        </Panel>
      </div>
    </main>
  );
}
