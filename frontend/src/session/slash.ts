// Chat commands that change a session's settings instead of sending a message: /model, /effort, /mode.
// Pure: the caller decides what to do with the result (call the settings route, or show the error).
export type SettingsChange = { model?: string | null; effort?: string | null; mode?: string };
export type Slash =
  | { kind: "message" }                                   // not a settings command: send it as a message
  | { kind: "change"; change: SettingsChange }
  | { kind: "error"; message: string };

export type SlashOptions = { models?: { id: string | null; label?: string }[]; efforts?: string[]; modes?: string[] };

const MODES = ["plan", "ask", "auto"];
const DEFAULTS = ["default", "none", "off"];

export function parseSlash(input: string, options: SlashOptions = {}): Slash {
  const match = input.trim().match(/^\/(model|effort|mode)(?:\s+(.*))?$/i);
  if (!match) return { kind: "message" };
  const command = match[1].toLowerCase();
  const value = (match[2] ?? "").trim();
  if (!value) return { kind: "error", message: `/${command} needs a value` };
  const lower = value.toLowerCase();
  if (command === "model") {
    if (DEFAULTS.includes(lower)) return { kind: "change", change: { model: null } };
    const known = options.models?.filter(m => m.id !== null) ?? [];
    if (!known.length) return { kind: "change", change: { model: value } };
    const hit = known.find(m => m.id!.toLowerCase() === lower || m.label?.toLowerCase() === lower);
    return hit ? { kind: "change", change: { model: hit.id } }
      : { kind: "error", message: `Unknown model "${value}". Choose ${known.map(m => m.id).join(", ")}.` };
  }
  if (command === "effort") {
    const levels = options.efforts ?? ["low", "medium", "high", "xhigh"];
    if (DEFAULTS.includes(lower)) return { kind: "change", change: { effort: null } };
    return levels.includes(lower) ? { kind: "change", change: { effort: lower } }
      : { kind: "error", message: `Unknown effort "${value}". Choose ${levels.join(", ")}.` };
  }
  const modes = options.modes ?? MODES;
  return modes.includes(lower) ? { kind: "change", change: { mode: lower } }
    : { kind: "error", message: `Unknown mode "${value}". Choose ${modes.join(", ")}.` };
}
