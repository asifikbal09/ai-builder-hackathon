"use client";

import { useEffect, useState } from "react";
import { IncidentWorkbench } from "@/components/IncidentWorkbench";
import { LearnTab, PlatformHealthTab } from "@/components/LearnAndOpsTabs";
import { ObserveTab } from "@/components/ObserveTab";
import { TokenUsageTab } from "@/components/TokenUsageTab";
import { DEMO_ROLES, RoleProfile, apiFetch } from "@/lib/api";

type TabId = "workbench" | "observe" | "learn" | "health" | "tokens";

interface TokenUsageSummary {
  model: string;
  total_tokens: number;
  total_llm_calls: number;
  avg_tokens_per_call: number;
  estimated_cost_usd: number;
}

export default function HomePage() {
  const [activeTab, setActiveTab] = useState<TabId>("workbench");
  const [role, setRole] = useState<RoleProfile>(DEMO_ROLES[0]);
  const [killSwitch, setKillSwitch] = useState<boolean>(false);
  const [instanceId, setInstanceId] = useState<string | null>(null);
  const [anyAlertFiring, setAnyAlertFiring] = useState<boolean>(false);
  const [tokenUsage, setTokenUsage] = useState<TokenUsageSummary | null>(null);

  async function refreshTokenUsage() {
    try {
      const res = await apiFetch<TokenUsageSummary>("/api/v1/ops/token-usage");
      setTokenUsage(res.data);
    } catch {
      // Non-critical telemetry poll.
    }
  }

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      apiFetch<{ is_enabled: boolean }>("/api/v1/controls/kill-switch"),
      apiFetch<{ instance_id: string; any_firing: boolean }>("/api/v1/ops/self-alerts"),
      apiFetch<TokenUsageSummary>("/api/v1/ops/token-usage"),
    ])
      .then(([ksRes, alertRes, tokRes]) => {
        if (cancelled) return;
        setKillSwitch(ksRes.data.is_enabled);
        setInstanceId(ksRes.instanceId || alertRes.data.instance_id);
        setAnyAlertFiring(alertRes.data.any_firing);
        setTokenUsage(tokRes.data);
      })
      .catch(() => {
        // Keep console usable even if API is momentarily restarting.
      });
    const timer = window.setInterval(() => {
      if (!cancelled) void refreshTokenUsage();
    }, 8000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  async function toggleKillSwitch() {
    const next = !killSwitch;
    const res = await apiFetch<{ is_enabled: boolean }>("/api/v1/controls/kill-switch", {
      method: "PUT",
      body: JSON.stringify({
        is_enabled: next,
        updated_by: role.actor,
        reason: next
          ? `Kill switch engaged by ${role.label}`
          : `Kill switch cleared by ${role.label}`,
      }),
    });
    setKillSwitch(res.data.is_enabled);
  }

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Persistent Top Command Bar */}
      <header className="sticky top-0 z-20 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto max-w-7xl px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-600 font-mono text-sm font-bold text-white">
              CB
            </div>
            <div>
              <h1 className="text-sm font-bold tracking-tight text-slate-900">
                CHA-BAGAN OPS AI — Kolapata Pay Incident Commander
              </h1>
              <p className="text-[11px] text-slate-500">
                {role.focus} · API{" "}
                <span className="font-mono font-semibold text-slate-700">
                  {instanceId || "connecting…"}
                </span>
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {/* Role Switcher */}
            <div className="flex items-center gap-1.5">
              <span className="text-xs text-slate-500">Role:</span>
              <select
                value={role.id}
                onChange={(e) => {
                  const found = DEMO_ROLES.find((r) => r.id === e.target.value);
                  if (found) setRole(found);
                }}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-800"
              >
                {DEMO_ROLES.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.label}
                  </option>
                ))}
              </select>
            </div>

            {/* Live LLM Token & Cost Tracker Pill */}
            {tokenUsage && (
              <button
                onClick={() => {
                  setActiveTab("tokens");
                  void refreshTokenUsage();
                }}
                title={`Model: ${tokenUsage.model} · Avg ${tokenUsage.avg_tokens_per_call} tok/call · Open Token Telemetry`}
                className="rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-1 font-mono text-xs font-semibold text-indigo-800 hover:bg-indigo-100"
              >
                LLM: {tokenUsage.total_tokens.toLocaleString()} tok · $
                {tokenUsage.estimated_cost_usd.toFixed(4)} ({tokenUsage.total_llm_calls} calls)
              </button>
            )}

            {/* Platform Self-Alert Status Pill */}
            <button
              onClick={() => setActiveTab("health")}
              className={`rounded-full px-2.5 py-1 text-xs font-semibold ${
                anyAlertFiring
                  ? "bg-rose-100 text-rose-800"
                  : "bg-emerald-100 text-emerald-800"
              }`}
            >
              {anyAlertFiring ? "Self-Alert Firing" : "Platform Healthy"}
            </button>

            {/* Live Global Kill Switch */}
            <button
              onClick={() => void toggleKillSwitch()}
              className={`rounded-lg px-3 py-1.5 text-xs font-bold transition ${
                killSwitch
                  ? "bg-rose-600 text-white hover:bg-rose-700"
                  : "border border-rose-300 bg-rose-50 text-rose-700 hover:bg-rose-100"
              }`}
            >
              {killSwitch ? "KILL SWITCH: ON (L0 LOCKED)" : "Kill Switch: OFF"}
            </button>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div className="mx-auto max-w-7xl px-4 flex gap-1 border-t border-slate-100">
          {(
            [
              ["workbench", "1. Incident Workbench"],
              ["observe", "2. Observe & SLO Config"],
              ["learn", "3. Learn & Calibration"],
              ["health", "4. Platform Health & Outbox"],
              ["tokens", "5. LLM Tokens & Cost"],
            ] as [TabId, string][]
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setActiveTab(id)}
              className={`border-b-2 px-4 py-2.5 text-xs font-semibold transition ${
                activeTab === id
                  ? "border-indigo-600 text-indigo-700"
                  : "border-transparent text-slate-600 hover:text-slate-900"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </header>

      {/* Global Kill Switch Warning Banner */}
      {killSwitch && (
        <div className="bg-rose-600 text-white text-center py-2 px-4 text-xs font-semibold">
          GLOBAL KILL SWITCH ENGAGED — All autonomous mutations are blocked and incidents are locked
          to L0 Observe-Only until cleared.
        </div>
      )}

      {/* Active Tab Content */}
      <main className="mx-auto max-w-7xl px-4 py-6">
        {activeTab === "workbench" && (
          <IncidentWorkbench role={role} onInstanceSeen={setInstanceId} />
        )}
        {activeTab === "observe" && <ObserveTab onInstanceSeen={setInstanceId} />}
        {activeTab === "learn" && <LearnTab />}
        {activeTab === "health" && <PlatformHealthTab />}
        {activeTab === "tokens" && <TokenUsageTab />}
      </main>
    </div>
  );
}
