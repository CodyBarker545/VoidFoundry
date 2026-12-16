/* Fields whose names suggest a credential are never rendered. */
const SECRET = /token|key|secret|password|passwd|credential/i;
export const HIDDEN = "hidden";

export function isSecretName(name: string): boolean {
  return SECRET.test(name);
}

export function display(name: string, value: unknown): string {
  if (isSecretName(name)) return HIDDEN;
  if (value === null || value === undefined) return "not reported";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (Array.isArray(value)) return value.length ? value.map(v => display(name, v)).join(", ") : "none";
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return entries.length ? entries.map(([k, v]) => `${k}: ${display(k, v)}`).join("; ") : "none";
  }
  return String(value);
}
