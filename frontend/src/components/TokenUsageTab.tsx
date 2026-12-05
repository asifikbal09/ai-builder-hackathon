"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

interface IncidentTokenRow {
  incident_id: string;
  tokens_used: number;
  llm_calls: number;
}

interface TokenUsageData {
  model: string;
  reasoning_adapter: string;
  total_tokens: number;
  total_llm_calls: number;
  incidents_analyzed: number;
  avg_tokens_per_call: number;
  total_duration_ms: number;
  budget_per_run: number;
  estimated_cost_usd: number;
  by_incident: IncidentTokenRow[];
}

export function TokenUsageTab() {
  const [data, setData] = useState<TokenUsageData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<TokenUsageData>("/api/v1/ops/token-usage");
      setData(res.data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load token usage");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading && !data) {
    return (
      <div className="rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
        Loading LLM token telemetry…
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-sm text-rose-700">
        {error}
      </div>
    );
  }

  if (!data) return null;

  const avgBudgetPct = data.budget_per_run
    ? Math.min(100, (data.avg_tokens_per_call / data.budget_per_run) * 100)
    : 0;
  const maxIncidentTokens = Math.max(1, ...data.by_incident.map((r) => r.tokens_used));

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-bold text-slate-900">
            LLM Token Telemetry & Cost Governance
          </h2>
          <p className="text-xs text-slate-500">
            Live token consumption from Postgres <span className="font-mono">agent_trajectories</span>{" "}
            · Model:{" "}
            <span className="font-mono font-semibold text-indigo-700">{data.model}</span> ·
            Adapter:{" "}
            <span className="font-mono font-semibold text-slate-700">{data.reasoning_adapter}</span>
          </p>
        </div>
        <button
          onClick={() => void load()}
          disabled={loading}
          className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
        >
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>

      {/* KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-4 shadow-sm">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-indigo-700">
            Total LLM Tokens
          </div>
          <div className="mt-1 font-mono text-2xl font-bold text-slate-900">
            {data.total_tokens.toLocaleString()}
          </div>
          <div className="mt-1 text-xs text-slate-600">
            Across {data.incidents_analyzed} incident(s)
          </div>
        </div>

        <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4 shadow-sm">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-emerald-700">
            Estimated Total Cost
          </div>
          <div className="mt-1 font-mono text-2xl font-bold text-slate-900">
            ${data.estimated_cost_usd.toFixed(6)}
          </div>
          <div className="mt-1 text-xs text-slate-600">
            Blended Flash rate ($0.50 / 1M tok)
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            LLM Calls & Avg Size
          </div>
          <div className="mt-1 font-mono text-2xl font-bold text-slate-900">
            {data.total_llm_calls}
          </div>
          <div className="mt-1 text-xs text-slate-600">
            Avg <span className="font-mono font-semibold">{data.avg_tokens_per_call}</span> tok / call
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            Budget Headroom
          </div>
          <div className="mt-1 font-mono text-2xl font-bold text-slate-900">
            {avgBudgetPct.toFixed(1)}%
          </div>
          <div className="mt-1 text-xs text-slate-600">
            Avg call vs {data.budget_per_run.toLocaleString()} tok hard cap
          </div>
        </div>
      </div>

      {/* Cost-Control Guardrails Summary */}
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center gap-2 text-xs">
        <span className="font-semibold text-slate-700">Active Cost Controls:</span>
        <span className="rounded-full bg-indigo-50 px-2.5 py-1 font-mono text-indigo-800">
          Hard Cap: {data.budget_per_run.toLocaleString()} tok / run
        </span>
        <span className="rounded-full bg-slate-100 px-2.5 py-1 font-mono text-slate-700">
          Max Steps: 6 · Max Time: 15s
        </span>
        <span className="rounded-full bg-emerald-50 px-2.5 py-1 font-mono text-emerald-800">
          0-Token Deterministic Triage, Safety Chain & GitOps
        </span>
        <span className="rounded-full bg-amber-50 px-2.5 py-1 font-mono text-amber-800">
          Total LLM Latency: {(data.total_duration_ms / 1000).toFixed(1)}s
        </span>
      </div>

      {/* Per-Incident Breakdown Table */}
      <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
        <h3 className="text-sm font-semibold text-slate-900">
          Token Usage by Incident (Top 10)
        </h3>
        {data.by_incident.length === 0 ? (
          <p className="text-xs text-slate-500">
            No LLM agent runs recorded yet. Run the bounded agent from Incident Workbench to populate.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-2 pr-4 font-semibold">Incident ID</th>
                  <th className="py-2 pr-4 font-semibold">LLM Calls</th>
                  <th className="py-2 pr-4 font-semibold">Tokens Used</th>
                  <th className="py-2 pr-4 font-semibold w-56">Relative / Budget Share</th>
                  <th className="py-2 font-semibold text-right">Est. Cost (USD)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.by_incident.map((row) => {
                  const relPct = Math.max(4, Math.round((row.tokens_used / maxIncidentTokens) * 100));
                  const budgetPct = ((row.tokens_used / data.budget_per_run) * 100).toFixed(1);
                  const rowCost = ((row.tokens_used / 1_000_000) * 0.5).toFixed(6);
                  return (
                    <tr key={row.incident_id} className="hover:bg-slate-50">
                      <td className="py-2.5 pr-4 font-mono font-semibold text-slate-800">
                        {row.incident_id}
                      </td>
                      <td className="py-2.5 pr-4 font-mono text-slate-700">{row.llm_calls}</td>
                      <td className="py-2.5 pr-4 font-mono font-semibold text-indigo-800">
                        {row.tokens_used.toLocaleString()}
                      </td>
                      <td className="py-2.5 pr-4">
                        <div className="flex items-center gap-2">
                          <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-100">
                            <div
                              className="h-full rounded-full bg-indigo-600"
                              style={{ width: `${relPct}%` }}
                            />
                          </div>
                          <span className="font-mono text-[11px] text-slate-500 w-12 text-right">
                            {budgetPct}%
                          </span>
                        </div>
                      </td>
                      <td className="py-2.5 font-mono text-right text-emerald-700">${rowCost}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
