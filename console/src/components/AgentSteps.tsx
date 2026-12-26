import type { Step } from "@/lib/types";

import { Time } from "./Time";

export function AgentSteps({ steps }: { steps: Step[] }) {
  if (steps.length === 0)
    return <p className="muted">The steps are written when the investigation finishes.</p>;
  return (
    <table>
      <thead>
        <tr>
          <th>Node</th>
          <th>Time</th>
          <th>Model requests</th>
          <th>Notes</th>
        </tr>
      </thead>
      <tbody>
        {steps.map((step) => (
          <tr key={step.seq}>
            <td>{step.node}</td>
            <td className="num">
              <Time value={step.started_at} /> (
              {((Date.parse(step.ended_at) - Date.parse(step.started_at)) / 1000).toFixed(1)} s)
            </td>
            <td className="num">{step.llm_requests}</td>
            <td>{step.note}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
