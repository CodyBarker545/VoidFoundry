import { useMemo } from "react";

type ContextEvent = { kind: string; data: Record<string, unknown>; at?: string };
type ContextState = {
  tokens: number;
  window: number | null;
  percent: number | null;
  compactions: number;
  lastCompactedAt?: string;
};

const tokenFormat = new Intl.NumberFormat("en-US");

export function contextState(events: readonly ContextEvent[]): ContextState | null {
  let tokens: number | null = null;
  let window: number | null = null;
  let compactions = 0;
  let lastCompactedAt: string | undefined;

  for (const { kind, data, at } of events) {
    if (kind !== "context.usage") continue;
    if (typeof data.tokens === "number" && Number.isFinite(data.tokens) && data.tokens >= 0) tokens = data.tokens;
    if (typeof data.window === "number" && Number.isFinite(data.window) && data.window > 0) window = data.window;
    if (data.compacted === true) {
      compactions++;
      lastCompactedAt = at;
    }
  }

  if (tokens === null) return null;
  return {
    tokens,
    window,
    percent: window === null ? null : Math.round((tokens / window) * 100),
    compactions,
    ...(lastCompactedAt === undefined ? {} : { lastCompactedAt }),
  };
}

export function ContextMeter({ events }: { events: readonly ContextEvent[] }) {
  const state = useMemo(() => contextState(events), [events]);
  if (!state) return null;

  const { tokens, window, percent, compactions } = state;
  // A native meter treats its high boundary as part of the middle range.
  const high = window === null ? undefined : window * 0.8 * (1 - Number.EPSILON);
  return <p className="wb-meta">
    {window === null
      ? `Context ${tokenFormat.format(tokens)} tokens`
      : <>{`Context ${tokenFormat.format(tokens)} / ${tokenFormat.format(window)} (${percent}%)`}{" "}
        <meter aria-label="Context used" min={0} max={window} low={0} high={high} optimum={0} value={tokens} />
      </>}
    {compactions > 0 && ` · compacted ×${compactions}`}
  </p>;
}
