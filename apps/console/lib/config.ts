export class ConfigurationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ConfigurationError";
  }
}

export function apiBaseUrl(): string {
  return (process.env.ACP_API_URL ?? "http://localhost:8000").replace(/\/+$/, "");
}

export function apiKey(): string {
  const key = process.env.ACP_API_KEY?.trim();
  if (!key) {
    throw new ConfigurationError(
      "ACP_API_KEY is not set. The console needs an API key for the tenant it should display.",
    );
  }
  return key;
}

export function consoleTitle(): string {
  return process.env.ACP_CONSOLE_TITLE?.trim() || "Agent Control Plane";
}
