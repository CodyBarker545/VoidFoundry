import type { Telemetry } from "./timeline";

const METRICS = [
  ["uncached_input", "Uncached input"], ["cache_write", "Cache write"], ["cache_read", "Cache read"],
  ["output", "Output"], ["reasoning_output", "Reasoning output"], ["requests", "Requests"], ["cli_cost_usd", "CLI cost (USD)"],
];

export function Usage({ label, telemetry }: { label: string; telemetry?: Telemetry }) {
  return <details className="wb-usage"><summary>{label}</summary><dl>
    {METRICS.map(([key, name]) => <div key={key}>
      <dt>{name}</dt><dd>{typeof telemetry?.[key] === "number" ? telemetry[key] : "Unavailable"}</dd>
    </div>)}
  </dl></details>;
}
