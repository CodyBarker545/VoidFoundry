import type { Telemetry } from "./timeline";

const METRICS = [
  ["uncached_input", "Uncached input"], ["cache_write", "Cache write"], ["cache_read", "Cache read"],
  ["output", "Output"], ["reasoning_output", "Reasoning output"], ["requests", "Requests"], ["cli_cost_usd", "CLI cost (USD)"],
];

const numbers = new Intl.NumberFormat("en-US");
export const formatNumber = (value: number) => numbers.format(value);
/** $0.24, or four decimals below one cent. */
export const formatMoney = (value: number) => "$" + (value > 0 && value < 0.01 ? value.toFixed(4) : value.toFixed(2));

/** Only the numbers the provider reported. With none, a turn shows nothing; the session entry (`always`) says so. */
export function Usage({ label, telemetry, always }: { label: string; telemetry?: Telemetry; always?: boolean }) {
  const shown = METRICS.filter(([key]) => typeof telemetry?.[key] === "number");
  if (!shown.length && !always) return null;
  return <details className="wb-usage"><summary>{label}</summary>
    {shown.length ? <dl>{shown.map(([key, name]) => <div key={key}><dt>{name}</dt><dd>{key === "cli_cost_usd" ? formatMoney(telemetry![key] as number) : formatNumber(telemetry![key] as number)}</dd></div>)}</dl>
      : <p>Nothing reported yet.</p>}
  </details>;
}
