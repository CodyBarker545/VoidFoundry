/* Client-side aggregation of the human session listing (GET /api/projects/{pid}/sessions).
   A metric the telemetry does not carry is null and is shown as unavailable, never as 0. */

export type SessionTelemetry = {
  uncached_input?: number | null; cache_write?: number | null; cache_read?: number | null;
  output?: number | null; cli_cost_usd?: number | null;
};
export type AnalyticsSession = {
  id: string; provider: string; model: string | null; state: string; created_at: string;
  turns?: number | null; tool_calls?: number | null; denials?: number | null;
  telemetry?: SessionTelemetry | null;
};
export type Metric = { total: number | null; reporting: number };
export type Summary = { key: string; provider: string; model: string | null; sessions: number;
  turns: Metric; toolCalls: Metric; denials: Metric; tokens: Metric; cost: Metric };

const num = (value: unknown) => (typeof value === "number" && Number.isFinite(value) ? value : null);

/** Input plus output tokens; unavailable unless both uncached input and output were reported. */
export function sessionTokens(session: AnalyticsSession): number | null {
  const t = session.telemetry;
  const input = num(t?.uncached_input), output = num(t?.output);
  if (input === null || output === null) return null;
  return input + output + (num(t?.cache_write) ?? 0) + (num(t?.cache_read) ?? 0);
}

const values = (s: AnalyticsSession) => ({
  turns: num(s.turns), toolCalls: num(s.tool_calls), denials: num(s.denials),
  tokens: sessionTokens(s), cost: num(s.telemetry?.cli_cost_usd),
});
type Values = ReturnType<typeof values>;
const KEYS: (keyof Values)[] = ["turns", "toolCalls", "denials", "tokens", "cost"];

function summarize(key: string, provider: string, model: string | null, list: AnalyticsSession[]): Summary {
  const out = { key, provider, model, sessions: list.length } as Summary;
  const rows = list.map(values);
  for (const k of KEYS) {
    const known = rows.map(r => r[k]).filter((v): v is number => v !== null);
    out[k] = { total: known.length ? known.reduce((a, b) => a + b, 0) : null, reporting: known.length };
  }
  return out;
}

export function aggregate(sessions: AnalyticsSession[]) {
  const group = (id: (s: AnalyticsSession) => string) => {
    const map = new Map<string, AnalyticsSession[]>();
    for (const s of sessions) map.set(id(s), [...(map.get(id(s)) ?? []), s]);
    return map;
  };
  const byProvider = [...group(s => s.provider)].sort(([a], [b]) => a.localeCompare(b))
    .map(([provider, list]) => summarize(provider, provider, null, list));
  const byModel = [...group(s => `${s.provider}\u0000${s.model ?? ""}`)].sort(([a], [b]) => a.localeCompare(b))
    .map(([key, list]) => summarize(key, list[0].provider, list[0].model, list));
  return { total: summarize("all", "all", null, sessions), byProvider, byModel };
}

export type SortKey = "date" | "provider" | "tokens";
/** Sessions with unavailable tokens always sort last, in either direction. */
export function sortSessions(sessions: AnalyticsSession[], key: SortKey, descending: boolean) {
  const sign = descending ? -1 : 1;
  return [...sessions].sort((a, b) => {
    if (key === "tokens") {
      const x = sessionTokens(a), y = sessionTokens(b);
      if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
      return sign * (x - y);
    }
    return sign * (key === "date" ? a.created_at.localeCompare(b.created_at)
      : a.provider.localeCompare(b.provider) || a.created_at.localeCompare(b.created_at));
  });
}
