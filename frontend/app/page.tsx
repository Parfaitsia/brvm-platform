export default function Home() {
  return (
    <main className="flex min-h-[calc(100vh-3rem)] flex-col items-center justify-center p-8">
      <div className="max-w-2xl text-center">
        <h1 className="mb-4 text-4xl font-bold tracking-tight">
          SIA <span className="text-accent">BRVM</span> Platform
        </h1>
        <p className="mb-8 text-lg text-zinc-400">
          Aide à la décision d&apos;investissement sur la Bourse Régionale des Valeurs Mobilières.
        </p>
        <div className="rounded-lg border border-zinc-800 bg-zinc-900/50 p-6">
          <p className="text-sm text-zinc-500">
            Phase 0 — fondation déployée. Les modules ingestion, ML, signaux et
            explications arrivent dans les prochaines phases.
          </p>
        </div>
      </div>
    </main>
  );
}
