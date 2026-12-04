export default function Home() {
  const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

  return (
    <main className="min-h-screen bg-zinc-950 text-zinc-100 flex items-center justify-center p-8">
      <div className="max-w-xl w-full rounded-xl border border-zinc-800 bg-zinc-900/60 p-8 space-y-4">
        <div className="flex items-center justify-between">
          <h1 className="text-2xl font-semibold tracking-tight">CHA-BAGAN OPS AI</h1>
          <span className="rounded-full bg-emerald-500/15 px-3 py-1 text-xs font-medium text-emerald-400">
            Operator Console
          </span>
        </div>
        <p className="text-sm text-zinc-400">
          Agentic AI Incident Commander for Kolapata Pay Service Mesh.
        </p>
        <div className="rounded-lg border border-zinc-800 bg-zinc-950/70 p-4 text-xs text-zinc-400 font-mono">
          API Endpoint: <span className="text-zinc-200">{apiUrl}</span>
        </div>
      </div>
    </main>
  );
}
