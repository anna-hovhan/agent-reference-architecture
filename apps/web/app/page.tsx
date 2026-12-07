import { HealthCard } from "./health-card";

export default function Home() {
  return (
    <main className="mx-auto max-w-2xl px-6 py-10">
      <h1 className="text-xl font-semibold">Support Ops Copilot</h1>
      <p className="mt-1 text-sm text-slate-600">
        Demo over invented seed data. This page checks the API through the same-origin <code>/api</code> path.
      </p>
      <section className="mt-6 rounded border border-slate-200 p-4">
        <HealthCard />
      </section>
    </main>
  );
}
