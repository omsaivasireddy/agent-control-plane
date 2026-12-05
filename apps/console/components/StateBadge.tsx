import { formatState } from "@/lib/format";

const TONES: Record<string, string> = {
  succeeded: "good",
  running: "live",
  approved: "accent",
  pending: "warn",
  waiting_approval: "warn",
  blocked: "danger",
  rejected: "danger",
  failed: "danger",
  unknown: "unknown",
  canceled: "muted",
};

export function StateBadge({ state }: { state: string | null }) {
  const tone = state ? (TONES[state] ?? "muted") : "muted";
  return (
    <span className={`badge badge--${tone}`}>
      <span className="badge__dot" aria-hidden="true" />
      {formatState(state)}
    </span>
  );
}
