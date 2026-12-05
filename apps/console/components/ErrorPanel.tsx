import { describeError } from "@/lib/api";
import { ConfigurationError } from "@/lib/config";

export function ErrorPanel({
  error,
  title = "Could not load this view",
}: {
  error: unknown;
  title?: string;
}) {
  const isConfiguration = error instanceof ConfigurationError;
  return (
    <section className="panel panel--error" role="alert">
      <h2>{title}</h2>
      <p>{describeError(error)}</p>
      {isConfiguration ? (
        <pre className="json">
          {`# docker compose\nACP_CONSOLE_API_KEY=acp_...\n\n# local\nACP_API_URL=http://localhost:8000\nACP_API_KEY=acp_...`}
        </pre>
      ) : (
        <p className="muted">
          The console reads the API on the server. If the API is up, check the key role and
          that the tenant still exists.
        </p>
      )}
    </section>
  );
}
