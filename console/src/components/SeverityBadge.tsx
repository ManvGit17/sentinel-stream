import type { Severity } from "@/lib/types";

// Status colours never carry meaning alone: the icon and the word go with them.
const LOOK: Record<Severity, { icon: string; color: string }> = {
  low: { icon: "●", color: "var(--good)" },
  medium: { icon: "▲", color: "var(--warning)" },
  high: { icon: "◆", color: "var(--serious)" },
  critical: { icon: "■", color: "var(--critical)" },
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span className="chip">
      <span aria-hidden style={{ color: LOOK[severity].color }}>
        {LOOK[severity].icon}
      </span>
      {severity}
    </span>
  );
}
