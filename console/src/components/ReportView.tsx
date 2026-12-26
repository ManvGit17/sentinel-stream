import type { Report } from "@/lib/types";

import { Markdown } from "./Markdown";

export function ReportView({ report }: { report: Report | null }) {
  if (!report) return <p className="muted">No report yet.</p>;
  return (
    <div data-testid="report">
      <p className="mb-2 flex flex-wrap gap-2">
        <span className="chip">verdict: {report.verdict ?? "none"}</span>
        {report.confidence !== null && (
          <span className="chip">confidence: {report.confidence.toFixed(2)}</span>
        )}
        <span className="chip">
          answered by: {[...new Set(Object.values(report.models))].join(", ") || "no model"}
        </span>
        <span className="chip" title="Estimates, not billed usage">
          ~{report.estimated_tokens} tokens · ~${report.estimated_cost_usd.toFixed(4)}
        </span>
      </p>
      <Markdown text={report.report_md} />
      {report.unsupported_claims.length > 0 && (
        <div role="alert" className="mt-2">
          <strong>
            <span aria-hidden>▲ </span>Claims the evidence does not support
          </strong>
          <ul>
            {report.unsupported_claims.map((claim) => (
              <li key={claim}>{claim}</li>
            ))}
          </ul>
        </div>
      )}
      {report.citations.length > 0 && (
        <details className="mt-2 text-sm">
          <summary>{report.citations.length} citations</summary>
          <ul>
            {report.citations.map((c, i) => (
              <li key={i}>
                <code>{c.evidence_id}</code> {c.claim}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
