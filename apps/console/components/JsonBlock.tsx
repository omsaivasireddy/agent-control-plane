export function JsonBlock({
  value,
  emptyLabel = "No value recorded.",
}: {
  value: unknown;
  emptyLabel?: string;
}) {
  if (value === null || value === undefined) {
    return <p className="muted">{emptyLabel}</p>;
  }
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}
