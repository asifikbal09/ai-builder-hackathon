"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, apiFetch, formatBST, pct } from "@/lib/api";

interface CalibrationPayload {
  calibration: {
    total_incidents: number;
    resolved_incidents: number;
    abstained_incidents: number;
    abstention_rate: number | null;
    confirmed_attributions: number;
    corrected_attributions: number;
    declined_attributions: number;
    proposed_attributions: number;
    attribution_precision: number | null;
    total_operator_corrections: number;
    guardrail_blocks: Record<string, number>;
  };
  operator_corrections: {
    id: string;
    incident_id: string;
    correction_type: string;
    rationale: string;
    actor: string;
    created_at: string;
  }[];
}

export function LearnTab() {
  const [data, setData] = useState<CalibrationPayload | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await apiFetch<CalibrationPayload>("/api/v1/learn/calibration");
      setData(res.data);
    } catch (e) {
      setError(e instanceof ApiError ? `${e.code}: ${e.detail}` : String(e));
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    apiFetch<CalibrationPayload>("/api/v1/learn/calibration")
      .then((res) => {
        if (!cancelled) {
          setData(res.data);
          setError(null);
        }
      })
      .catch((e) => {
        if (!cancelled) setError(e instanceof ApiError ? `${e.code}: ${e.detail}` : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return <div className="rounded-lg bg-rose-50 p-4 text-sm text-rose-700">{error}</div>;
  }
  if (!data) {
    return <div className="text-sm text-slate-500">Loading calibration metrics…</div>;
  }

  const c = data.calibration;
  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h2 className="text-base font-semibold text-slate-900">
          Learn — Attribution Calibration & Guardrail Telemetry (R14)
        </h2>
        <button
          onClick={() => void load()}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          Refresh
        </button>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-xs text-slate-500">Attribution Precision</div>
          <div className="mt-1 text-2xl font-bold text-slate-900">
            {pct(c.attribution_precision)}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            Confirmed {c.confirmed_attributions} · Corrected {c.corrected_attributions} · Declined{" "}
            {c.declined_attributions}
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-xs text-slate-500">Abstention Rate (NEEDS_REVIEW)</div>
          <div className="mt-1 text-2xl font-bold text-slate-900">{pct(c.abstention_rate)}</div>
          <div className="mt-1 text-xs text-slate-500">
            {c.abstained_incidents} of {c.total_incidents} incidents
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-xs text-slate-500">Resolved Incidents</div>
          <div className="mt-1 text-2xl font-bold text-emerald-700">{c.resolved_incidents}</div>
          <div className="mt-1 text-xs text-slate-500">
            Operator corrections stored: {c.total_operator_corrections}
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-xs text-slate-500">Guardrail Blocks</div>
          <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
            {Object.entries(c.guardrail_blocks).map(([k, v]) => (
              <span
                key={k}
                className="rounded-full bg-slate-100 px-2 py-0.5 font-mono text-slate-700"
              >
                {k}: {v}
              </span>
            ))}
          </div>
        </div>
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <h3 className="text-sm font-semibold text-slate-900 mb-3">
          Operator Corrections Ledger (Reused Automatically in `/incidents/analyze`)
        </h3>
        {data.operator_corrections.length === 0 ? (
          <p className="text-xs text-slate-500">
            No operator corrections recorded yet. Edit a plan or correct/decline an attribution in the
            Incident Workbench to see it appear here and be reused automatically.
          </p>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-200 text-slate-500">
              <tr>
                <th className="py-2 pr-3">Incident</th>
                <th className="py-2 pr-3">Type</th>
                <th className="py-2 pr-3">Actor</th>
                <th className="py-2 pr-3">Rationale</th>
                <th className="py-2">Recorded (BST)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 text-slate-700">
              {data.operator_corrections.map((row) => (
                <tr key={row.id}>
                  <td className="py-2 pr-3 font-mono font-semibold">{row.incident_id}</td>
                  <td className="py-2 pr-3">{row.correction_type}</td>
                  <td className="py-2 pr-3">{row.actor}</td>
                  <td className="py-2 pr-3">{row.rationale}</td>
                  <td className="py-2 font-mono">{formatBST(row.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

interface SelfAlertsPayload {
  instance_id: string;
  any_firing: boolean;
  alerts: {
    name: string;
    severity: string;
    firing: boolean;
    value: number;
    threshold: number;
    summary: string;
  }[];
}

interface OutboxRow {
  id: string;
  aggregate_id: string;
  topic: string;
  status: string;
  attempts: number;
  created_at: string;
  dispatched_at: string | null;
}

interface ServiceRow {
  id: string;
  display_name: string;
  owning_team: string;
  is_edge_path: boolean;
  notes: string | null;
}

export function PlatformHealthTab() {
  const [alerts, setAlerts] = useState<SelfAlertsPayload | null>(null);
  const [outbox, setOutbox] = useState<OutboxRow[]>([]);
  const [services, setServices] = useState<ServiceRow[]>([]);
  const [metricsText, setMetricsText] = useState<string>("");
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [aRes, oRes, sRes, mRes] = await Promise.all([
      apiFetch<SelfAlertsPayload>("/api/v1/ops/self-alerts"),
      apiFetch<OutboxRow[]>("/api/v1/ops/outbox"),
      apiFetch<ServiceRow[]>("/api/v1/services"),
      apiFetch<string>("/metrics"),
    ]);
    setAlerts(aRes.data);
    setOutbox(oRes.data);
    setServices(sRes.data);
    setMetricsText(mRes.data);
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      apiFetch<SelfAlertsPayload>("/api/v1/ops/self-alerts"),
      apiFetch<OutboxRow[]>("/api/v1/ops/outbox"),
      apiFetch<ServiceRow[]>("/api/v1/services"),
      apiFetch<string>("/metrics"),
    ])
      .then(([aRes, oRes, sRes, mRes]) => {
        if (cancelled) return;
        setAlerts(aRes.data);
        setOutbox(oRes.data);
        setServices(sRes.data);
        setMetricsText(mRes.data);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  async function dispatchNow() {
    const res = await apiFetch<{ dispatched_count: number; failed_count: number }>(
      "/api/v1/ops/outbox/dispatch",
      { method: "POST" }
    );
    setNotice(
      `Outbox dispatch complete: dispatched=${res.data.dispatched_count}, failed=${res.data.failed_count}`
    );
    await load();
  }

  return (
    <div className="space-y-6">
      {notice && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2 text-sm text-emerald-800">
          {notice}
        </div>
      )}

      {/* 3 Platform Self-Alerts */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-semibold text-slate-900">
            Platform Self-Observability Alerts (R13) — Instance `{alerts?.instance_id ?? "—"}`
          </h3>
          <button
            onClick={() => void load()}
            className="rounded border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
          >
            Refresh
          </button>
        </div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {alerts?.alerts.map((a) => (
            <div
              key={a.name}
              className={`rounded-lg border p-3 ${
                a.firing
                  ? "border-rose-300 bg-rose-50"
                  : "border-emerald-200 bg-emerald-50/50"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs font-semibold text-slate-900">{a.name}</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                    a.firing ? "bg-rose-600 text-white" : "bg-emerald-600 text-white"
                  }`}
                >
                  {a.firing ? "FIRING" : "OK"}
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-600">{a.summary}</p>
              <div className="mt-1 font-mono text-[11px] text-slate-500">
                value={a.value} / threshold={a.threshold}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Transactional Outbox */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-semibold text-slate-900">
            Transactional Outbox Queue ({outbox.length} events)
          </h3>
          <button
            onClick={() => void dispatchNow()}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            Dispatch Pending Now
          </button>
        </div>
        {outbox.length === 0 ? (
          <p className="text-xs text-slate-500">No outbox events yet.</p>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-200 text-slate-500">
              <tr>
                <th className="py-2 pr-3">Incident</th>
                <th className="py-2 pr-3">Topic</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Attempts</th>
                <th className="py-2">Dispatched (BST)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 text-slate-700">
              {outbox.map((o) => (
                <tr key={o.id}>
                  <td className="py-2 pr-3 font-mono">{o.aggregate_id}</td>
                  <td className="py-2 pr-3 font-mono">{o.topic}</td>
                  <td className="py-2 pr-3 font-semibold">{o.status}</td>
                  <td className="py-2 pr-3">{o.attempts}</td>
                  <td className="py-2 font-mono">{formatBST(o.dispatched_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Kolapata Pay Service Catalog */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <h3 className="text-sm font-semibold text-slate-900 mb-3">
          Kolapata Pay Service Directory ({services.length} Services)
        </h3>
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-200 text-slate-500">
            <tr>
              <th className="py-2 pr-3">Service ID</th>
              <th className="py-2 pr-3">Owner</th>
              <th className="py-2 pr-3">Edge Path</th>
              <th className="py-2">Notes</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 text-slate-700">
            {services.map((s) => (
              <tr key={s.id}>
                <td className="py-2 pr-3 font-mono font-semibold">{s.id}</td>
                <td className="py-2 pr-3">{s.owning_team}</td>
                <td className="py-2 pr-3">
                  <span
                    className={`rounded-full px-2 py-0.5 font-medium ${
                      s.is_edge_path
                        ? "bg-indigo-100 text-indigo-700"
                        : "bg-slate-100 text-slate-600"
                    }`}
                  >
                    {s.is_edge_path ? "Edge Path" : "Off-Path"}
                  </span>
                </td>
                <td className="py-2 text-slate-600">{s.notes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Live /metrics preview */}
      <div className="rounded-xl border border-slate-200 bg-slate-950 p-4 text-slate-100">
        <div className="text-xs font-semibold uppercase tracking-wide text-slate-400 mb-2">
          Live Prometheus `/metrics` Exposition
        </div>
        <pre className="max-h-56 overflow-auto text-xs font-mono">{metricsText}</pre>
      </div>
    </div>
  );
}
