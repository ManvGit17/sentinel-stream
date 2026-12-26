export function AttackChips({ techniques }: { techniques: string[] }) {
  if (techniques.length === 0) return <span className="muted">no technique</span>;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {techniques.map((id) => (
        <a
          key={id}
          className="chip"
          data-testid="attack-chip"
          href={`https://attack.mitre.org/techniques/${id.replace(".", "/")}/`}
          target="_blank"
          rel="noopener noreferrer"
        >
          {id}
        </a>
      ))}
    </span>
  );
}
