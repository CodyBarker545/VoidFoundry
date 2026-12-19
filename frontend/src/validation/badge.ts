/* One place that maps a state word to a design-system badge (text always stays visible: never colour alone). */
export type Tone = "success" | "warning" | "danger" | "info" | "neutral";

const TONES: Record<string, Tone> = {
  passed: "success", completed: "success", approved: "success", validated: "success", merged: "success",
  active: "success", ok: "success", confirmed: "success",
  failed: "danger", validation_failed: "danger", revert_failed: "danger", blocked: "danger",
  escalated: "danger", rejected: "danger",
  running: "info", queued: "info", proposed: "info", kept: "info",
  cancelled: "warning", interrupted: "warning", superseded: "warning", stale: "warning",
  reverted: "warning", orphaned: "warning", held: "warning",
};

export function tone(state: string): Tone {
  return TONES[state] ?? "neutral";
}

/** Class names for a status badge: `badge badge-success` and so on. */
export function badge(state: string): string {
  return `badge badge-${tone(state)}`;
}
