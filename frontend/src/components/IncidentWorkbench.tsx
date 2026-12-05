"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  HistoryEvent,
  Incident,
  RemediationPlan,
  RoleProfile,
  SCENARIOS,
  TrajectoryStep,
  apiFetch,
  formatBST,
  pct,
} from "@/lib/api";

const LIFECYCLE_STEPS = [
  "DETECTED",
  "ATTRIBUTED",
  "PLANNING",
  "AWAITING_APPROVAL",
  "EXECUTING",
  "VERIFYING",
  "RESOLVED",
];

function badgeForStatus(status: string): string {
  switch (status) {
    case "RESOLVED":
      return "bg-emerald-100 text-emerald-800 border-emerald-200";
    case "NEEDS_REVIEW":
    case "ESCALATED":
      return "bg-amber-100 text-amber-800 border-amber-200";
    case "AWAITING_APPROVAL":
      return "bg-indigo-100 text-indigo-800 border-indigo-200";
    default:
      return "bg-slate-100 text-slate-800 border-slate-200";
  }
}

function badgeForSeverity(sev: string): string {
  if (sev === "SEV-1") return "bg-rose-600 text-white";
  if (sev === "SEV-2") return "bg-amber-500 text-white";
  if (sev === "SEV-3") return "bg-sky-600 text-white";
  return "bg-slate-500 text-white";
}

function badgeForGuardrail(decision: string): string {
  if (decision === "allow") return "bg-emerald-100 text-emerald-800";
  if (decision === "flag_injection") return "bg-rose-100 text-rose-800";
  if (decision === "policy_deny") return "bg-amber-100 text-amber-800";
  return "bg-purple-100 text-purple-800";
}

interface PriorHint {
  incident_id: string;
  corrected_mesh_object_id: string | null;
  corrected_field: string | null;
  rationale: string;
  match_reason: string;
}

export function IncidentWorkbench({
  role,
  onInstanceSeen,
}: {
  role: RoleProfile;
  onInstanceSeen: (id: string | null) => void;
}) {
  const [scenarioId, setScenarioId] = useState("A");
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [plans, setPlans] = useState<RemediationPlan[]>([]);
  const [trajectory, setTrajectory] = useState<TrajectoryStep[]>([]);
  const [history, setHistory] = useState<HistoryEvent[]>([]);
  const [priorHints, setPriorHints] = useState<PriorHint[]>([]);
  const [pirMarkdown, setPirMarkdown] = useState<string | null>(null);

  // Operator interactive controls
  const [busy, setBusy] = useState(false);
  const [banner, setBanner] = useState<{ kind: "ok" | "err"; title: string; detail: string } | null>(
    null
  );
  const [showCorrectForm, setShowCorrectForm] = useState(false);
  const [correctField, setCorrectField] = useState("trafficPolicy.connectionPool.tcp.maxConnections");
  const [correctRationale, setCorrectRationale] = useState("");
  const [reasoningAdapter, setReasoningAdapter] = useState<"rules" | "gemini" | "fault">("rules");
  const [faultMode, setFaultMode] = useState<string>("hallucinated_ref");
  const [idemKey, setIdemKey] = useState("revert-key-001");
  const [isDirectPatch, setIsDirectPatch] = useState(false);
  const [simulateSagaFailure, setSimulateSagaFailure] = useState(false);
  const [causeRemoved, setCauseRemoved] = useState(true);
  const [symptomResolved, setSymptomResolved] = useState(true);
  const [postSli, setPostSli] = useState("0.9996");
  const [editRestoreVal, setEditRestoreVal] = useState("");

  const selected = incidents.find((i) => i.id === selectedId) || null;

  const refreshIncidents = useCallback(
    async (preferId?: string) => {
      const res = await apiFetch<Incident[]>("/api/v1/incidents");
      onInstanceSeen(res.instanceId);
      setIncidents(res.data);
      if (preferId) {
        setSelectedId(preferId);
      } else if (res.data.length > 0 && !selectedId) {
        setSelectedId(res.data[0].id);
      }
    },
    [onInstanceSeen, selectedId]
  );

  const refreshDetails = useCallback(async (incId: string) => {
    const [pRes, tRes, hRes] = await Promise.all([
      apiFetch<RemediationPlan[]>(`/api/v1/incidents/${incId}/plans`),
      apiFetch<TrajectoryStep[]>(`/api/v1/incidents/${incId}/trajectory`),
      apiFetch<HistoryEvent[]>(`/api/v1/history/${incId}`),
    ]);
    setPlans(pRes.data);
    setTrajectory(tRes.data);
    setHistory(hRes.data);
  }, []);

  useEffect(() => {
    let cancelled = false;
    apiFetch<Incident[]>("/api/v1/incidents")
      .then((res) => {
        if (cancelled) return;
        onInstanceSeen(res.instanceId);
        setIncidents(res.data);
        if (res.data.length > 0) {
          setSelectedId((prev) => prev ?? res.data[0].id);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [onInstanceSeen]);

  useEffect(() => {
    if (!selectedId) return;
    let cancelled = false;
    Promise.all([
      apiFetch<RemediationPlan[]>(`/api/v1/incidents/${selectedId}/plans`),
      apiFetch<TrajectoryStep[]>(`/api/v1/incidents/${selectedId}/trajectory`),
      apiFetch<HistoryEvent[]>(`/api/v1/history/${selectedId}`),
    ])
      .then(([pRes, tRes, hRes]) => {
        if (cancelled) return;
        setPlans(pRes.data);
        setTrajectory(tRes.data);
        setHistory(hRes.data);
        setPirMarkdown(null);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [selectedId]);

  async function runAction<T>(fn: () => Promise<T>, onSuccessMsg?: (res: T) => string) {
    setBusy(true);
    setBanner(null);
    try {
      const res = await fn();
      if (onSuccessMsg) {
        setBanner({ kind: "ok", title: "Action completed", detail: onSuccessMsg(res) });
      }
      if (selectedId) {
        await Promise.all([refreshIncidents(selectedId), refreshDetails(selectedId)]);
      }
      return res;
    } catch (e) {
      if (e instanceof ApiError) {
        setBanner({ kind: "err", title: `${e.status} ${e.code}`, detail: `${e.message} — ${e.detail}` });
      } else {
        setBanner({ kind: "err", title: "Error", detail: String(e) });
      }
      if (selectedId) {
        await Promise.all([refreshIncidents(selectedId), refreshDetails(selectedId)]);
      }
      return undefined;
    } finally {
      setBusy(false);
    }
  }

  async function launchScenario() {
    setBusy(true);
    setBanner(null);
    setPriorHints([]);
    try {
      const res = await apiFetch<{
        incident: Incident;
        prior_correction_hints: PriorHint[];
      }>("/api/v1/incidents/analyze", {
        method: "POST",
        body: JSON.stringify({ scenario_id: scenarioId, service_id: "payments-api", actor: role.actor }),
      });
      onInstanceSeen(res.instanceId);
      setPriorHints(res.data.prior_correction_hints || []);
      setIdemKey(`revert-${res.data.incident.id.toLowerCase()}-1`);
      await refreshIncidents(res.data.incident.id);
      await refreshDetails(res.data.incident.id);
      setBanner({
        kind: "ok",
        title: `Scenario ${scenarioId} Analyzed → ${res.data.incident.status}`,
        detail: `${res.data.incident.id} (${res.data.incident.severity}): ${res.data.incident.summary}`,
      });
    } catch (e) {
      setBanner({
        kind: "err",
        title: e instanceof ApiError ? `${e.status} ${e.code}` : "Error",
        detail: e instanceof ApiError ? e.detail : String(e),
      });
    } finally {
      setBusy(false);
    }
  }

  const latestPlan = plans[0] || null;
  const primaryAction = latestPlan?.actions[0] || null;

  return (
    <div className="space-y-5">
      {/* Scenario Launcher Strip */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-end gap-3">
        <div className="min-w-[280px] flex-1">
          <label className="block text-xs font-semibold uppercase text-slate-500 mb-1">
            Replay Scenario Fixture into Pipeline (Observe → Correlate → Attribute → Blast Radius)
          </label>
          <select
            value={scenarioId}
            onChange={(e) => setScenarioId(e.target.value)}
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900"
          >
            {SCENARIOS.map((s) => (
              <option key={s.id} value={s.id}>
                [{s.group}] Scenario {s.id} — {s.title}
              </option>
            ))}
          </select>
        </div>
        <button
          disabled={busy}
          onClick={() => void launchScenario()}
          className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-indigo-700 disabled:opacity-50"
        >
          {busy ? "Running…" : "Analyze Scenario & Open Incident"}
        </button>
      </div>

      {/* Feedback / Predictable Section 12 Error Banner */}
      {banner && (
        <div
          className={`rounded-xl border px-4 py-3 text-sm ${
            banner.kind === "ok"
              ? "border-emerald-200 bg-emerald-50 text-emerald-900"
              : "border-rose-300 bg-rose-50 text-rose-900"
          }`}
        >
          <div className="font-semibold">{banner.title}</div>
          <div className="text-xs mt-0.5">{banner.detail}</div>
        </div>
      )}

      {/* Main Split: Left Incident Queue + Right Guided Workbench */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Left Queue */}
        <aside className="lg:col-span-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm h-fit">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-slate-900">
              Incident Queue ({incidents.length})
            </h2>
            <button
              onClick={() => void refreshIncidents()}
              className="text-xs text-indigo-600 hover:underline"
            >
              Refresh
            </button>
          </div>
          {incidents.length === 0 ? (
            <p className="text-xs text-slate-500 py-6 text-center">
              No incidents yet. Select a scenario above (e.g. <strong>Scenario A</strong> or{" "}
              <strong>Scenario Q</strong>) and click <strong>Analyze Scenario</strong>.
            </p>
          ) : (
            <div className="space-y-2 max-h-[680px] overflow-y-auto pr-1">
              {incidents.map((inc) => {
                const active = inc.id === selectedId;
                return (
                  <button
                    key={inc.id}
                    onClick={() => setSelectedId(inc.id)}
                    className={`w-full text-left rounded-lg border p-3 transition ${
                      active
                        ? "border-indigo-500 bg-indigo-50/50 ring-1 ring-indigo-500"
                        : "border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-bold text-slate-900">{inc.id}</span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${badgeForSeverity(
                          inc.severity
                        )}`}
                      >
                        {inc.severity}
                      </span>
                    </div>
                    <div className="mt-1 line-clamp-2 text-xs text-slate-700">{inc.summary}</div>
                    <div className="mt-2 flex items-center justify-between text-[11px]">
                      <span
                        className={`rounded-full border px-2 py-0.5 font-medium ${badgeForStatus(
                          inc.status
                        )}`}
                      >
                        {inc.status}
                      </span>
                      <span className="font-mono text-slate-500">{inc.autonomy_level}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </aside>

        {/* Right Guided Workbench */}
        <section className="lg:col-span-8 space-y-5">
          {!selected ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm text-slate-500">
              Select an incident on the left or launch a scenario above to walk through the 8-stage
              CHA-BAGAN OPS AI workflow.
            </div>
          ) : (
            <>
              {/* Header + Lifecycle Progress Stepper */}
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-base font-bold text-slate-900">
                        {selected.id}
                      </span>
                      <span
                        className={`rounded px-2 py-0.5 text-xs font-bold ${badgeForSeverity(
                          selected.severity
                        )}`}
                      >
                        {selected.severity}
                      </span>
                      <span
                        className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold ${badgeForStatus(
                          selected.status
                        )}`}
                      >
                        {selected.status}
                      </span>
                    </div>
                    <p className="mt-1 text-sm text-slate-800">{selected.summary}</p>
                    <p className="mt-0.5 text-xs text-slate-500">{selected.severity_reason}</p>
                  </div>

                  {/* Autonomy Level Selector */}
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-medium text-slate-600">Autonomy:</span>
                    <select
                      value={selected.autonomy_level}
                      onChange={(e) =>
                        void runAction(
                          () =>
                            apiFetch(`/api/v1/incidents/${selected.id}`, {
                              method: "PATCH",
                              body: JSON.stringify({
                                autonomy_level: e.target.value,
                                actor: role.actor,
                                reason: `Operator (${role.label}) switched autonomy to ${e.target.value}`,
                              }),
                            }),
                          () => `Autonomy level updated to ${e.target.value}.`
                        )
                      }
                      className="rounded border border-slate-300 bg-white px-2 py-1 text-xs font-mono font-semibold text-slate-900"
                    >
                      <option value="L0">L0 Observe</option>
                      <option value="L1">L1 Suggest</option>
                      <option value="L2">L2 Act w/ Approval</option>
                      <option value="L3">L3 Act w/ Guardrails</option>
                    </select>
                  </div>
                </div>

                {/* Lifecycle Stepper */}
                <div className="flex flex-wrap gap-1.5 pt-2 border-t border-slate-100">
                  {LIFECYCLE_STEPS.map((st) => {
                    const isCurrent = selected.status === st;
                    return (
                      <span
                        key={st}
                        className={`rounded-md px-2 py-1 text-[11px] font-mono ${
                          isCurrent
                            ? "bg-indigo-600 font-bold text-white"
                            : "bg-slate-100 text-slate-500"
                        }`}
                      >
                        {st}
                      </span>
                    );
                  })}
                  {(selected.status === "NEEDS_REVIEW" || selected.status === "ESCALATED") && (
                    <span className="rounded-md bg-amber-500 px-2 py-1 text-[11px] font-mono font-bold text-white">
                      {selected.status}
                    </span>
                  )}
                </div>

                {/* Key Metrics Strip */}
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-slate-500">User-Visible Error Rate</div>
                    <div className="font-mono text-sm font-bold text-slate-900">
                      {pct(selected.user_visible_error_rate)}
                    </div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-slate-500">Internal Error Rate</div>
                    <div className="font-mono text-sm font-bold text-slate-900">
                      {pct(selected.internal_error_rate)}
                    </div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-slate-500">Retry Amplification</div>
                    <div className="font-mono text-sm font-bold text-slate-900">
                      {selected.retry_amplification_factor
                        ? `${Number(selected.retry_amplification_factor).toFixed(2)}×`
                        : "1.00×"}
                    </div>
                  </div>
                  <div className="rounded-lg bg-slate-50 p-2.5">
                    <div className="text-slate-500">30d Budget Consumed</div>
                    <div className="font-mono text-sm font-bold text-slate-900">
                      {pct(selected.error_budget_consumed)}
                    </div>
                  </div>
                </div>
              </div>

              {/* Prior Operator Correction Hints (R14 Reuse) */}
              {priorHints.length > 0 && (
                <div className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-900">
                  <div className="font-semibold">
                    Prior Operator Correction Hint Reused Automatically (R14)
                  </div>
                  {priorHints.map((h) => (
                    <div key={h.incident_id} className="mt-1">
                      From <span className="font-mono font-semibold">{h.incident_id}</span> (
                      {h.match_reason}): <strong>{h.corrected_field || h.corrected_mesh_object_id}</strong>{" "}
                      — {h.rationale}
                    </div>
                  ))}
                </div>
              )}

              {/* Card 1: Attribution, Evidence & Blast Radius */}
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold text-slate-900">
                    1. Attribution, Evidence & Blast Radius (R2, R3, R9, R10)
                  </h3>
                  <div className="flex gap-2">
                    <button
                      disabled={busy}
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/v1/incidents/${selected.id}/attribution`, {
                              method: "POST",
                              body: JSON.stringify({
                                decision: "confirm",
                                actor: role.actor,
                                rationale: `Confirmed by ${role.label}`,
                              }),
                            }),
                          () => "Attribution confirmed and recorded in audit history."
                        )
                      }
                      className="rounded-md bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-700"
                    >
                      Confirm Cause
                    </button>
                    <button
                      disabled={busy}
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch(`/api/v1/incidents/${selected.id}/attribution`, {
                              method: "POST",
                              body: JSON.stringify({
                                decision: "decline",
                                actor: role.actor,
                                rationale: `Declined by ${role.label} — requesting deeper review`,
                              }),
                            }),
                          () => "Attribution declined; incident moved to NEEDS_REVIEW."
                        )
                      }
                      className="rounded-md border border-amber-400 bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800 hover:bg-amber-100"
                    >
                      Decline → Review
                    </button>
                    <button
                      onClick={() => setShowCorrectForm((v) => !v)}
                      className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      Correct Cause
                    </button>
                  </div>
                </div>

                {showCorrectForm && (
                  <div className="rounded-lg border border-indigo-200 bg-indigo-50/40 p-3 flex flex-wrap items-end gap-2">
                    <div className="flex-1 min-w-[180px]">
                      <label className="block text-[11px] font-medium text-slate-600">
                        Corrected Field
                      </label>
                      <input
                        value={correctField}
                        onChange={(e) => setCorrectField(e.target.value)}
                        className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs font-mono text-slate-900"
                      />
                    </div>
                    <div className="flex-1 min-w-[180px]">
                      <label className="block text-[11px] font-medium text-slate-600">
                        Rationale
                      </label>
                      <input
                        value={correctRationale}
                        onChange={(e) => setCorrectRationale(e.target.value)}
                        placeholder="Why this is the real culprit"
                        className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
                      />
                    </div>
                    <button
                      onClick={() => {
                        setShowCorrectForm(false);
                        void runAction(
                          () =>
                            apiFetch(`/api/v1/incidents/${selected.id}/attribution`, {
                              method: "POST",
                              body: JSON.stringify({
                                decision: "correct",
                                mesh_object_id: "DestinationRule/ledger-service",
                                field: correctField,
                                failure_mode:
                                  selected.attributions[0]?.failure_mode || "upstream_overflow",
                                actor: role.actor,
                                rationale: correctRationale || "Operator manual correction",
                              }),
                            }),
                          () => "Operator correction saved (will be reused on future incidents)."
                        );
                      }}
                      className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Save Correction
                    </button>
                  </div>
                )}

                {/* Ranked Attribution Candidates */}
                <div className="space-y-2">
                  {selected.attributions.map((attr) => (
                    <div
                      key={attr.id}
                      className={`rounded-lg border p-3 text-xs ${
                        attr.status === "ruled_out"
                          ? "border-slate-200 bg-slate-50 text-slate-500"
                          : "border-slate-300 bg-white text-slate-800"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="font-mono font-semibold">
                          #{attr.rank} [{attr.status.toUpperCase()}] {attr.failure_mode}
                          {attr.mesh_object_id ? ` → ${attr.mesh_object_id}` : ""}
                        </div>
                        {attr.field && (
                          <span className="font-mono text-[11px] bg-slate-100 px-2 py-0.5 rounded">
                            {attr.field}: {attr.previous_value} → {attr.current_value}
                          </span>
                        )}
                      </div>
                      <p className="mt-1">{attr.rationale}</p>
                      {attr.evidence.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {attr.evidence.map((ev) => (
                            <span
                              key={ev.id}
                              title={ev.summary}
                              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                                ev.evidence_type === "gap"
                                  ? "bg-amber-100 text-amber-800"
                                  : "bg-indigo-50 text-indigo-700"
                              }`}
                            >
                              {ev.evidence_type}:{ev.evidence_ref_id}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>

                {/* Blast Radius */}
                {selected.blast_radius.length > 0 && (
                  <div className="overflow-x-auto">
                    <div className="text-xs font-semibold text-slate-700 mb-1">Blast Radius</div>
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-200 text-slate-500">
                        <tr>
                          <th className="py-1.5 pr-3">Service</th>
                          <th className="py-1.5 pr-3">Route</th>
                          <th className="py-1.5 pr-3">Pod</th>
                          <th className="py-1.5 pr-3">Merchant</th>
                          <th className="py-1.5 pr-3">User Reqs</th>
                          <th className="py-1.5">User Error Rate</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 text-slate-700">
                        {selected.blast_radius.map((br) => (
                          <tr key={br.id}>
                            <td className="py-1.5 pr-3 font-mono">{br.service_id}</td>
                            <td className="py-1.5 pr-3 font-mono">{br.route || "—"}</td>
                            <td className="py-1.5 pr-3 font-mono">{br.pod_name || "—"}</td>
                            <td className="py-1.5 pr-3 font-mono">{br.merchant_id || "all"}</td>
                            <td className="py-1.5 pr-3">
                              {br.user_visible_requests.toLocaleString()}
                            </td>
                            <td className="py-1.5 font-mono">{pct(br.user_visible_error_rate)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {/* Card 2: Bounded Agent Loop & Guardrails (R15, R16) */}
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold text-slate-900">
                    2. Bounded Agent Loop & 5-Layer Guardrails (R15, R16)
                  </h3>
                  <div className="flex flex-wrap items-center gap-2">
                    <select
                      value={reasoningAdapter}
                      onChange={(e) =>
                        setReasoningAdapter(e.target.value as "rules" | "gemini" | "fault")
                      }
                      className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
                    >
                      <option value="rules">Rules Adapter (Offline)</option>
                      <option value="gemini">Gemini LLM + Circuit Breaker</option>
                      <option value="fault">Fault Adapter (Scenario R)</option>
                    </select>
                    {reasoningAdapter === "fault" && (
                      <select
                        value={faultMode}
                        onChange={(e) => setFaultMode(e.target.value)}
                        className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
                      >
                        <option value="hallucinated_ref">hallucinated_ref</option>
                        <option value="malformed_json">malformed_json</option>
                        <option value="invented_probability">invented_probability</option>
                        <option value="repeat_plan">repeat_plan (loop)</option>
                        <option value="budget_exceeded">budget_exceeded</option>
                        <option value="unauthorized_tool">unauthorized_tool</option>
                      </select>
                    )}
                    <button
                      disabled={busy}
                      onClick={() =>
                        void runAction(
                          () =>
                            apiFetch<{ result: { completed: boolean; halted_reason: string | null } }>(
                              `/api/v1/incidents/${selected.id}/agent/run`,
                              {
                                method: "POST",
                                body: JSON.stringify({
                                  scenario_id: scenarioId,
                                  reasoning_adapter: reasoningAdapter,
                                  fault_mode: faultMode,
                                  actor: role.actor,
                                }),
                              }
                            ),
                          (r) =>
                            r.data.result.completed
                              ? "Bounded agent loop completed safely; trajectory recorded."
                              : `Guardrail halted agent: ${r.data.result.halted_reason}`
                        )
                      }
                      className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800"
                    >
                      Run Bounded Agent
                    </button>
                  </div>
                </div>

                {trajectory.length > 0 && (() => {
                  const incTokens = trajectory.reduce((sum, s) => sum + (s.tokens_used || 0), 0);
                  const budgetPct = Math.min(100, Math.round((incTokens / 8000) * 100));
                  const incCost = ((incTokens / 1_000_000) * 0.5).toFixed(5);
                  return (
                  <div className="space-y-1.5">
                    <div className="rounded-lg border border-indigo-100 bg-indigo-50/70 px-3 py-2 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-indigo-900">
                        <span className="font-semibold">
                          Incident LLM Tokens: {incTokens.toLocaleString()} / 8,000 ({budgetPct}%)
                        </span>
                        <span className="text-indigo-700">Est. Cost: ${incCost}</span>
                      </div>
                      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-indigo-100">
                        <div
                          className="h-full rounded-full bg-indigo-600 transition-all"
                          style={{ width: `${budgetPct}%` }}
                        />
                      </div>
                    </div>
                    {trajectory.map((step) => (
                      <div
                        key={step.id}
                        className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs flex flex-wrap items-start justify-between gap-2"
                      >
                        <div>
                          <span className="font-mono font-bold text-slate-700">
                            Step {step.step_number} [{step.agent_role}]
                          </span>{" "}
                          <span className="text-slate-700">{step.reasoning_summary}</span>
                          {step.tokens_used > 0 && (
                            <span className="ml-2 rounded bg-indigo-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-800">
                              {step.tokens_used} tok
                            </span>
                          )}
                          {step.tool_name && (
                            <span className="ml-2 font-mono text-[11px] text-indigo-700">
                              tool={step.tool_name}
                            </span>
                          )}
                          {step.guardrail_detail && (
                            <div className="mt-0.5 font-mono text-[11px] text-rose-700">
                              {step.guardrail_detail}
                            </div>
                          )}
                        </div>
                        <span
                          className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${badgeForGuardrail(
                            step.guardrail_decision
                          )}`}
                        >
                          {step.guardrail_decision}
                        </span>
                      </div>
                    ))}
                  </div>
                  );
                })()}
              </div>

              {/* Card 3: Recovery Ladder, Safety Chain & Idempotent Execution (R4, R5, R11) */}
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold text-slate-900">
                    3. Recovery Ladder, Safety Chain & GitOps Execution (R4, R5, R11)
                  </h3>
                  <button
                    disabled={busy}
                    onClick={() =>
                      void runAction(
                        () =>
                          apiFetch(`/api/v1/incidents/${selected.id}/plans`, {
                            method: "POST",
                            body: JSON.stringify({ created_by: role.actor }),
                          }),
                        () => "Recovery ladder plan proposed with safety classifications."
                      )
                    }
                    className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
                  >
                    Propose Recovery Plan
                  </button>
                </div>

                {latestPlan && primaryAction && (
                  <div className="space-y-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-bold text-slate-900">
                        {latestPlan.id} · Action: {primaryAction.ladder_level} (
                        {primaryAction.idempotency_class})
                      </span>
                      <span className="rounded-full bg-slate-200 px-2 py-0.5 font-mono font-semibold text-slate-800">
                        approval={latestPlan.approval_state} · exec={primaryAction.execution_state}
                      </span>
                    </div>
                    <div className="text-slate-600">
                      Target: <span className="font-mono">{primaryAction.target_mesh_object_id || selected.service_id}</span>{" "}
                      · {primaryAction.reversibility_assessment}
                    </div>

                    {/* Approve / Edit / Reject / Escalate */}
                    <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-200">
                      <input
                        value={editRestoreVal}
                        onChange={(e) => setEditRestoreVal(e.target.value)}
                        placeholder="Optional edit restore_value (e.g. 150)"
                        className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900 w-56"
                      />
                      <button
                        disabled={busy}
                        onClick={() =>
                          void runAction(
                            () =>
                              apiFetch(`/api/v1/incidents/${selected.id}/approvals`, {
                                method: "POST",
                                body: JSON.stringify({
                                  plan_id: latestPlan.id,
                                  decision: "approved",
                                  actor: role.actor,
                                  role: role.role,
                                  rationale: editRestoreVal
                                    ? `Edited restore_value to ${editRestoreVal} and approved`
                                    : `Approved by ${role.label}`,
                                  ...(editRestoreVal
                                    ? {
                                        edited_params: {
                                          ...primaryAction.params,
                                          restore_value: editRestoreVal,
                                        },
                                      }
                                    : {}),
                                }),
                              }),
                            () =>
                              editRestoreVal
                                ? "Plan edited (correction recorded) and approved."
                                : "Plan approved; incident moved to EXECUTING."
                          )
                        }
                        className="rounded bg-emerald-600 px-2.5 py-1 font-medium text-white hover:bg-emerald-700"
                      >
                        {editRestoreVal ? "Edit & Approve" : "Approve Plan"}
                      </button>
                      <button
                        disabled={busy}
                        onClick={() =>
                          void runAction(
                            () =>
                              apiFetch(`/api/v1/incidents/${selected.id}/approvals`, {
                                method: "POST",
                                body: JSON.stringify({
                                  plan_id: latestPlan.id,
                                  decision: "rejected",
                                  actor: role.actor,
                                  role: role.role,
                                  rationale: `Rejected by ${role.label}`,
                                }),
                              }),
                            () => "Plan rejected; incident returned to NEEDS_REVIEW."
                          )
                        }
                        className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1 font-medium text-rose-700"
                      >
                        Reject
                      </button>
                      <button
                        disabled={busy}
                        onClick={() =>
                          void runAction(
                            () =>
                              apiFetch(`/api/v1/incidents/${selected.id}/approvals`, {
                                method: "POST",
                                body: JSON.stringify({
                                  plan_id: latestPlan.id,
                                  decision: "escalated",
                                  actor: role.actor,
                                  role: role.role,
                                  rationale: `Escalated by ${role.label}`,
                                }),
                              }),
                            () => "Plan escalated to human ownership."
                          )
                        }
                        className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1 font-medium text-amber-800"
                      >
                        Escalate
                      </button>
                    </div>

                    {/* Idempotent Execute Controls */}
                    <div className="flex flex-wrap items-center gap-3 pt-2 border-t border-slate-200">
                      <input
                        value={idemKey}
                        onChange={(e) => setIdemKey(e.target.value)}
                        className="rounded border border-slate-300 bg-white px-2 py-1 font-mono text-xs text-slate-900 w-52"
                        placeholder="idempotency_key"
                      />
                      <label className="flex items-center gap-1 text-slate-700">
                        <input
                          type="checkbox"
                          checked={isDirectPatch}
                          onChange={(e) => setIsDirectPatch(e.target.checked)}
                        />
                        Direct Patch
                      </label>
                      <label className="flex items-center gap-1 text-slate-700">
                        <input
                          type="checkbox"
                          checked={simulateSagaFailure}
                          onChange={(e) => setSimulateSagaFailure(e.target.checked)}
                        />
                        Simulate Saga Failure
                      </label>
                      <button
                        disabled={busy}
                        onClick={() =>
                          void runAction(
                            () =>
                              apiFetch<{
                                execution_state: string;
                                action_replayed: boolean;
                                replay_count: number;
                                outcome?: {
                                  branch?: string | null;
                                  commit_sha?: string | null;
                                  mode?: string;
                                };
                              }>(`/api/v1/incidents/${selected.id}/actions`, {
                                method: "POST",
                                body: JSON.stringify({
                                  plan_id: latestPlan.id,
                                  action_id: primaryAction.id,
                                  action: primaryAction.ladder_level,
                                  target:
                                    primaryAction.target_mesh_object_id || selected.service_id,
                                  actor: role.actor,
                                  idempotency_key: idemKey,
                                  is_direct_patch: isDirectPatch,
                                  simulate_saga_failure: simulateSagaFailure,
                                }),
                              }),
                            (r) =>
                              r.data.action_replayed
                                ? `200 IDEMPOTENT REPLAY #${r.data.replay_count} — side effect NOT applied twice!`
                                : r.data.outcome?.commit_sha
                                  ? `201 Committed on ${r.data.outcome.branch} (${r.data.outcome.commit_sha}) + Outbox enqueued.`
                                  : `201 Executed (${r.data.execution_state}) + Outbox event enqueued.`
                          )
                        }
                        className="rounded bg-slate-900 px-3 py-1.5 font-semibold text-white hover:bg-slate-800"
                      >
                        Execute / Replay Action
                      </button>
                    </div>
                    {primaryAction.outcome &&
                      Boolean(primaryAction.outcome.branch || primaryAction.outcome.diff) && (
                        <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2 font-mono text-emerald-900">
                            <span className="font-semibold">GitOps Commit:</span>
                            {typeof primaryAction.outcome.branch === "string" && (
                              <span className="rounded bg-emerald-100 px-1.5 py-0.5">
                                {primaryAction.outcome.branch}
                              </span>
                            )}
                            {typeof primaryAction.outcome.commit_sha === "string" && (
                              <span className="rounded bg-slate-900 px-1.5 py-0.5 text-white">
                                {primaryAction.outcome.commit_sha}
                              </span>
                            )}
                            {typeof primaryAction.outcome.file_path === "string" && (
                              <span className="text-emerald-800">
                                {primaryAction.outcome.file_path}
                              </span>
                            )}
                          </div>
                          {typeof primaryAction.outcome.diff === "string" && (
                            <pre className="overflow-x-auto rounded bg-slate-950 p-2 font-mono text-[11px] text-emerald-200">
                              {primaryAction.outcome.diff}
                            </pre>
                          )}
                        </div>
                      )}
                  </div>
                )}
              </div>

              {/* Card 4: Separate Verification & Human-Only Closure (R6, R12) */}
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                <h3 className="text-sm font-semibold text-slate-900">
                  4. Separate Verification & Human-Only Closure (R6, R12)
                </h3>
                <div className="flex flex-wrap items-center gap-4 text-xs text-slate-700">
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={causeRemoved}
                      onChange={(e) => setCauseRemoved(e.target.checked)}
                    />
                    Cause Removed ({selected.cause_removed_at ? "verified" : "pending"})
                  </label>
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={symptomResolved}
                      onChange={(e) => setSymptomResolved(e.target.checked)}
                    />
                    Symptom Resolved ({selected.symptom_resolved_at ? "verified" : "pending"})
                  </label>
                  <div className="flex items-center gap-1">
                    <span>Post-SLI:</span>
                    <input
                      value={postSli}
                      onChange={(e) => setPostSli(e.target.value)}
                      className="w-20 rounded border border-slate-300 px-2 py-1 font-mono text-xs text-slate-900"
                    />
                  </div>
                  <button
                    disabled={busy}
                    onClick={() =>
                      void runAction(
                        () =>
                          apiFetch<{ summary: string }>(
                            `/api/v1/incidents/${selected.id}/verification`,
                            {
                              method: "POST",
                              body: JSON.stringify({
                                cause_removed: causeRemoved,
                                symptom_resolved: symptomResolved,
                                post_sli: Number(postSli),
                                actor: role.actor,
                                note: `Verification recorded by ${role.label}`,
                              }),
                            }
                          ),
                        (r) => r.data.summary
                      )
                    }
                    className="rounded bg-indigo-600 px-3 py-1.5 font-semibold text-white hover:bg-indigo-700"
                  >
                    Record Verification
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-100">
                  <button
                    disabled={busy}
                    onClick={() =>
                      void runAction(
                        () =>
                          apiFetch(`/api/v1/incidents/${selected.id}/closure`, {
                            method: "POST",
                            body: JSON.stringify({
                              actor: role.actor,
                              actor_type: "human",
                              note: `Closed by human (${role.label}) after verified recovery`,
                            }),
                          }),
                        () => "Incident RESOLVED by human closure with error budget recorded."
                      )
                    }
                    className="rounded bg-emerald-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-800"
                  >
                    Close Incident (Human Only)
                  </button>
                  <button
                    disabled={busy}
                    onClick={() =>
                      void runAction(() =>
                        apiFetch(`/api/v1/incidents/${selected.id}/closure`, {
                          method: "POST",
                          body: JSON.stringify({
                            actor: "auto-agent",
                            actor_type: "bot",
                            note: "Testing human-only closure boundary",
                          }),
                        })
                      )
                    }
                    className="rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50"
                  >
                    Test Bot Closure (403)
                  </button>
                  <button
                    onClick={async () => {
                      const res = await apiFetch<string>(
                        `/api/v1/incidents/${selected.id}/pir?format=markdown`
                      );
                      setPirMarkdown(res.data);
                    }}
                    className="ml-auto rounded border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100"
                  >
                    Generate PIR (Markdown)
                  </button>
                </div>

                {pirMarkdown && (
                  <div className="rounded-lg bg-slate-950 p-3 text-slate-100">
                    <div className="flex items-center justify-between mb-1">
                      <span className="text-[11px] font-semibold uppercase text-slate-400">
                        Post-Incident Review (R14)
                      </span>
                      <button
                        onClick={() => setPirMarkdown(null)}
                        className="text-xs text-slate-400 hover:text-white"
                      >
                        Close
                      </button>
                    </div>
                    <pre className="max-h-64 overflow-auto whitespace-pre-wrap text-xs font-mono">
                      {pirMarkdown}
                    </pre>
                  </div>
                )}
              </div>

              {/* Card 5: Chronological Audit Trail (BST UTC+6) */}
              <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
                <h3 className="text-sm font-semibold text-slate-900 mb-3">
                  5. Append-Only Decision & Audit History ({history.length} events · BST UTC+6)
                </h3>
                <div className="space-y-1.5 max-h-56 overflow-y-auto text-xs">
                  {history.map((ev) => (
                    <div
                      key={ev.id}
                      className="flex flex-wrap items-baseline justify-between gap-2 border-b border-slate-100 pb-1.5"
                    >
                      <div>
                        <span className="font-mono font-semibold text-indigo-700">
                          {ev.event_type}
                        </span>{" "}
                        <span className="text-slate-700">{ev.note}</span>{" "}
                        <span className="text-slate-400">({ev.actor})</span>
                      </div>
                      <span className="font-mono text-[11px] text-slate-500">
                        {formatBST(ev.occurred_at)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
