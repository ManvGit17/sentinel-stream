"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import type { AuditRow, Decision, Me, Proposal } from "@/lib/types";

interface Props {
  incidentId: string;
  proposals: Proposal[];
  decisions: Decision[];
  audit: AuditRow[];
  me: Me | null;
  onChange: () => void;
}

export function Proposals({ incidentId, proposals, decisions, audit, me, onChange }: Props) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  const decide = async (proposal: Proposal, decision: "approved" | "rejected") => {
    setBusy(proposal.proposal_id);
    setError("");
    try {
      await api(`/incidents/${incidentId}/decision`, {
        proposal_id: proposal.proposal_id,
        decision,
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "the decision failed");
    }
    setBusy("");
    onChange();
  };

  if (proposals.length === 0) return <p className="muted">No action was proposed.</p>;
  const allowed = proposals.filter((p) => p.gate_allowed);
  const decided = allowed.filter((p) =>
    decisions.some((d) => d.proposal_id === p.proposal_id),
  ).length;
  return (
    <div>
      <p className="muted mb-2 text-sm">
        Actions are simulated: they are recorded, never carried out.
      </p>
      {allowed.length > 0 && (
        <p className="mb-2 text-sm" data-testid="decided-count">
          {decided} of {allowed.length} decided; actions run when all are decided.
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      <ul>
        {proposals.map((proposal) => {
          const decision = decisions.find((d) => d.proposal_id === proposal.proposal_id);
          const executed = audit.some((a) => a.proposal_id === proposal.proposal_id);
          const status = decision?.decision ?? proposal.status;
          return (
            <li
              key={proposal.proposal_id}
              className="border-b py-2"
              style={{ borderColor: "var(--line)" }}
              data-testid="proposal"
              data-allowed={proposal.gate_allowed}
              data-status={status}
              data-executed={executed}
            >
              <div className="flex flex-wrap items-center gap-2">
                <strong>
                  {proposal.action_type} {proposal.target}
                </strong>
                <span className="chip">{status}</span>
                {executed && <span className="chip">✓ recorded (simulated)</span>}
                {decision && <span className="muted text-sm">by {decision.analyst}</span>}
              </div>
              <p className="muted text-sm">{proposal.rationale}</p>
              {!proposal.gate_allowed && (
                <p className="text-sm">
                  <span aria-hidden>■ </span>Blocked by the gate: {proposal.gate_reason}
                </p>
              )}
              {proposal.gate_allowed && !decision && me && (
                <div className="mt-1 flex gap-2">
                  <button
                    className="button"
                    disabled={busy !== ""}
                    onClick={() => decide(proposal, "approved")}
                  >
                    Approve
                  </button>
                  <button
                    className="button"
                    disabled={busy !== ""}
                    onClick={() => decide(proposal, "rejected")}
                  >
                    Reject
                  </button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
