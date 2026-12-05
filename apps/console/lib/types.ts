export type Role = "agent" | "approver" | "admin" | "viewer";

export interface Principal {
  tenant_id: string;
  api_key_id: string | null;
  role: Role;
  auth_method: string;
}

export interface ActionSummary {
  id: string;
  run_id: string | null;
  tool: string;
  args_digest: string;
  state: string;
  policy_mode: string | null;
  policy_reason: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface ActionDetail extends ActionSummary {
  args: Record<string, unknown>;
  result: Record<string, unknown> | null;
}

export interface ActionList {
  items: ActionSummary[];
  next_cursor: string | null;
}

export interface RunSummary {
  id: string;
  status: string;
  next_step: number;
  total_steps: number;
  source_run_id: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface RunStep {
  index: number;
  tool: string;
  args_digest: string;
  state: string | null;
  action_id: string | null;
}

export interface Budget {
  scope: string;
  limit_micros: number | null;
  limit_actions: number | null;
  spent_micros: number;
  spent_actions: number;
  remaining_micros: number | null;
  remaining_actions: number | null;
}

export interface RunDetail extends RunSummary {
  steps: RunStep[];
  budget: Budget | null;
}

export interface RunList {
  items: RunSummary[];
  next_cursor: string | null;
}

export interface UsageSummary {
  calls: number;
  cached_calls: number;
  cache_hit_rate: number;
  input_tokens: number;
  output_tokens: number;
  cost_micros: number;
  unpriced_calls: number;
  saved_cost_micros: number;
}

export interface UsageRange {
  since?: string;
  until?: string;
}
