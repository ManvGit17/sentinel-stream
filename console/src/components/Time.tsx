/** Local time; the UTC value is the tooltip. */
export function Time({ value, date = false }: { value: string; date?: boolean }) {
  const at = new Date(value);
  return (
    <time dateTime={at.toISOString()} title={`${at.toISOString()} (UTC)`}>
      {date ? at.toLocaleString() : at.toLocaleTimeString()}
    </time>
  );
}
