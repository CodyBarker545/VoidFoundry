import { queryOptions } from "@tanstack/react-query";
import type { RunDetail } from "../Execution";

// Opening several runs or listing patches can request many different run IDs at once.
const maxConcurrent = 3;
let active = 0;
const waiting: (() => void)[] = [];

async function readRun(url: string, signal: AbortSignal): Promise<RunDetail> {
  if (active < maxConcurrent) active++;
  else await new Promise<void>(resolve => waiting.push(resolve));
  try {
    signal.throwIfAborted();
    const response = await fetch(url, { signal, cache: "no-store", headers: { "X-Void-Foundry": "local" } });
    if (!response.ok) throw new Error("Run unavailable.");
    return await response.json();
  } finally {
    const next = waiting.shift();
    if (next) next(); // Transfer this slot to the next reader.
    else active--;
  }
}

export function runDetailQuery(projectId: string, runId: string) {
  const url = `/api/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}`;
  return queryOptions({ queryKey: [url], retry: false, queryFn: ({ signal }) => readRun(url, signal) });
}
