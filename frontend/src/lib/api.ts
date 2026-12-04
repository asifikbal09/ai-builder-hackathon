export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8000";

export type RoleProfile = {
  id: string;
  label: string;
  actor: string;
  role: string;
  focus: string;
};

export const DEMO_ROLES: RoleProfile[] = [
  {
    id: "sre",
    label: "SRE On-Call",
    actor: "sre-oncall@kolapata.example",
    role: "sre-oncall",
    focus: "Triage burn rate, run agent, approve & verify recovery",
  },
  {
    id: "platform",
    label: "Platform Engineer",
    actor: "platform-mesh@kolapata.example",
    role: "sre-lead",
    focus: "Inspect mesh object/field diffs, GitOps self-heal & outbox",
  },
  {
    id: "owner",
    label: "Service Owner",
    actor: "payments-owner@kolapata.example",
    role: "service-owner",
    focus: "Verify evidence links and confirm/correct/decline attributions",
  },
  {
    id: "manager",
    label: "Engineering Manager",
    actor: "eng-mgr@kolapata.example",
    role: "incident-commander",
    focus: "Track 30-day error budget, calibration metrics & PIRs",
  },
];

export const SCENARIOS: { id: string; group: string; title: string }[] = [
  { id: "A", group: "Baseline", title: "Connection pool collapsed (UO)" },
  { id: "B", group: "Baseline", title: "Canary is failing (excluded)" },
  { id: "C", group: "Baseline", title: "Mesh is shedding (429/RL)" },
  { id: "D", group: "Baseline", title: "Retries amplified it (URX)" },
  { id: "E", group: "Baseline", title: "One pod crashed (SEV-2)" },
  { id: "F", group: "Baseline", title: "Human emergency change (22m)" },
  { id: "G", group: "Baseline", title: "Two controllers fight (self-heal)" },
  { id: "H", group: "Baseline", title: "Remediation failed (escalate)" },
  { id: "I", group: "Advanced", title: "Two changes 6m apart" },
  { id: "J", group: "Advanced", title: "Delayed effect (3h vs 5m)" },
  { id: "K", group: "Advanced", title: "Change outside Git (flag)" },
  { id: "L", group: "Advanced", title: "Cause outside mesh (DB 503)" },
  { id: "M", group: "Advanced", title: "Metastable retry storm" },
  { id: "N", group: "Advanced", title: "Gray failure (latency p99)" },
  { id: "O", group: "Advanced", title: "Alert storm (1 upstream)" },
  { id: "P", group: "Advanced", title: "Blind spot (telemetry gaps)" },
  { id: "Q", group: "Agentic", title: "Prompt injection in telemetry" },
  { id: "R", group: "Agentic", title: "Faulty model & loop budget" },
];

export class ApiError extends Error {
  status: number;
  code: string;
  detail: string;

  constructor(status: number, code: string, message: string, detail: string) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

export async function apiFetch<T>(
  path: string,
  init?: RequestInit
): Promise<{ data: T; status: number; instanceId: string | null }> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });
  const instanceId = res.headers.get("x-instance-id");
  const ctype = res.headers.get("content-type") || "";
  const isJson = ctype.includes("application/json");
  const body = isJson ? await res.json() : await res.text();

  if (!res.ok) {
    if (isJson && body && typeof body === "object") {
      throw new ApiError(
        res.status,
        String(body.error || `HTTP_${res.status}`),
        String(body.message || res.statusText),
        String(body.detail || body.message || "")
      );
    }
    throw new ApiError(res.status, `HTTP_${res.status}`, res.statusText, String(body));
  }
  return { data: body as T, status: res.status, instanceId };
}

/** Display UTC ISO timestamps in Bangladesh Standard Time (UTC+6) per Section 3. */
export function formatBST(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return (
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Dhaka",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(d) + " BST"
  );
}

export function pct(val: number | string | null | undefined, digits = 2): string {
  if (val === null || val === undefined) return "—";
  const n = typeof val === "string" ? Number(val) : val;
  if (Number.isNaN(n)) return "—";
  return `${(n * 100).toFixed(digits)}%`;
}

export interface AttributionEvidence {
  id: string;
  evidence_type: string;
  evidence_ref_id: string;
  summary: string;
}

export interface IncidentAttribution {
  id: string;
  mesh_object_id: string | null;
  change_event_id: string | null;
  field: string | null;
  previous_value: string | null;
  current_value: string | null;
  failure_mode: string;
  rank: number;
  status: string;
  rationale: string;
  actor: string;
  evidence: AttributionEvidence[];
}

export interface BlastRadiusRow {
  id: string;
  service_id: string;
  route: string | null;
  pod_name: string | null;
  merchant_id: string | null;
  user_visible_requests: number;
  user_visible_error_rate: string;
}

export interface Incident {
  id: string;
  service_id: string;
  summary: string;
  status: string;
  severity: string;
  severity_reason: string;
  autonomy_level: string;
  error_budget_consumed: string;
  retry_amplification_factor: string | null;
  internal_error_rate: string | null;
  user_visible_error_rate: string | null;
  cause_removed_at: string | null;
  symptom_resolved_at: string | null;
  closed_at: string | null;
  closed_by: string | null;
  created_at: string;
  attributions: IncidentAttribution[];
  blast_radius: BlastRadiusRow[];
}

export interface RemediationAction {
  id: string;
  plan_id: string;
  step_order: number;
  ladder_level: string;
  target_mesh_object_id: string | null;
  idempotency_class: string;
  reversibility_assessment: string;
  blast_radius_scope: string;
  requires_approval: boolean;
  refused_by_guard: string | null;
  refusal_reason: string | null;
  execution_state: string;
  params: Record<string, unknown>;
  outcome: Record<string, unknown> | null;
}

export interface RemediationPlan {
  id: string;
  incident_id: string;
  approval_state: string;
  approved_by: string | null;
  approved_role: string | null;
  approval_rationale: string | null;
  created_by: string;
  actions: RemediationAction[];
}

export interface TrajectoryStep {
  id: string;
  step_number: number;
  agent_role: string;
  reasoning_summary: string;
  tool_name: string | null;
  tool_args: Record<string, unknown> | null;
  tool_result: Record<string, unknown> | null;
  guardrail_decision: string;
  guardrail_detail: string | null;
  duration_ms: number;
  tokens_used: number;
  created_at: string;
}

export interface HistoryEvent {
  id: string;
  event_type: string;
  actor: string;
  actor_role: string | null;
  note: string;
  occurred_at: string;
}

export interface SloConfig {
  id: string;
  service_id: string;
  objective: string;
  window_days: number;
  latency_p99_threshold_ms: number | null;
  exclude_canary: boolean;
  exclude_mesh_rejected: boolean;
  exclude_retries: boolean;
  budgeting_method: "occurrences" | "timeslices";
  low_traffic_min_requests: number;
}
