// Hand-written to match services/gateway/src/gateway/schemas.py (see services/gateway/openapi.json).

export type Severity = "low" | "medium" | "high" | "critical";

export interface Me {
  username: string;
  role: "analyst" | "admin";
}

export interface Meta {
  llm_backend: "exchange" | "scripted";
  version: string;
}

export interface IncidentSummary {
  incident_id: string;
  revision: number;
  status: string;
  severity: Severity;
  key_type: string;
  key_value: string;
  first_seen: string;
  last_seen: string;
  alert_count: number;
  verdict: string | null;
  techniques: string[];
  degraded: boolean;
  needs_full_run: boolean;
  cached_from: string | null;
}

export interface IncidentPage {
  items: IncidentSummary[];
  next_cursor: string | null;
}

export interface Citation {
  evidence_id: string;
  claim: string;
}

export interface Report {
  revision: number;
  verdict: string | null;
  confidence: number | null;
  severity: string | null;
  report_md: string;
  techniques: string[];
  citations: Citation[];
  unsupported_claims: string[];
  models: Record<string, string>;
  estimated_tokens: number;
  estimated_cost_usd: number;
  degraded: boolean;
  cached_from: string | null;
}

export interface Step {
  seq: number;
  node: string;
  started_at: string;
  ended_at: string;
  llm_requests: number;
  note: string;
}

export interface Proposal {
  proposal_id: string;
  revision: number;
  action_type: string;
  target: string;
  rationale: string;
  evidence_id: string;
  gate_allowed: boolean;
  gate_reason: string;
  status: string;
}

export interface Decision {
  proposal_id: string;
  decision: "approved" | "rejected";
  analyst: string;
  decided_at: string;
  note: string | null;
}

export interface AuditRow {
  proposal_id: string;
  action_type: string;
  target: string;
  decision: string;
  decided_by: string;
  decided_at: string;
  simulated: boolean;
  recorded_at: string;
}

export interface Followup {
  id: string;
  question: string;
  asked_by: string;
  status: "queued" | "waiting_llm" | "answered" | "failed" | "refused";
  answer_md: string | null;
  citations: Citation[];
  reason: string | null;
  created_at: string;
}

export interface IncidentDetail {
  summary: IncidentSummary;
  report: Report | null;
  steps: Step[];
  proposals: Proposal[];
  decisions: Decision[];
  audit: AuditRow[];
  followups: Followup[];
  langfuse_url: string | null;
}

export interface TopFeature {
  name: string;
  value: number | string | null;
  contribution: number;
}

export interface Alert {
  event_id: string;
  ts: string;
  kind: string;
  label: string;
  score: number;
  anomaly_score: number | null;
  src_ip: string | null;
  dst_ip: string | null;
  host: string | null;
  top_features: TopFeature[];
}

export type LiveAlert = Pick<
  Alert,
  "event_id" | "ts" | "kind" | "label" | "score" | "src_ip" | "dst_ip" | "host"
>;

export interface AlertBatch {
  count_since_last: number;
  by_label: Record<string, number>;
  latest: LiveAlert[];
}
