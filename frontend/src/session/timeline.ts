// Pure folding of a session's recorded events into turns and items (no DOM). The transcript renders the result.
export type Telemetry = Record<string, number | null | string[]>;
export type Entry = { sequence: number; kind: string; data: Record<string, unknown>; at?: string };

export type TextItem = { kind: "message" | "reasoning"; key: number; text: string };
export type ToolItem = { kind: "tool"; key: number; label: string; summary: string; status: string; input: string; output: string; exit?: number; truncated?: boolean };
export type ApprovalItem = { kind: "approval"; key: number; id: string; label: string; details: unknown; outcome?: string };
export type Item = TextItem | ToolItem | ApprovalItem |
  { kind: "file"; key: number; path: string; change: string; diff: string; added: number; removed: number } |
  { kind: "plan"; key: number; data: Record<string, unknown> } |
  { kind: "notice"; key: number; text: string; tone?: "warning" | "lifecycle"; title?: string; sticky?: boolean } |
  { kind: "sent"; key: number; text: string; images: number; attachments: string[] } |
  { kind: "checkpoint"; key: number; checkpoint: number; turn: number; reason: string; undoes?: boolean } |
  { kind: "collapsed"; key: number; entries: { label: string; data: Record<string, unknown> }[] } |
  { kind: "other"; key: number; entries: { key?: number; label: string; data: Record<string, unknown> }[] } |
  { kind: "context"; key: number; text: string; source: string; data: Record<string, unknown> };
export type Turn = { key: number; number?: number; items: Item[]; outcome?: string; status?: "completed" | "failed" | "interrupted"; failure?: string; undone?: boolean };

export const OUTPUT_LIMIT = 8_000;
export const text = (x: unknown) => typeof x === "string" ? x : "";
export const object = (x: unknown): Record<string, unknown> =>
  x && typeof x === "object" && !Array.isArray(x) ? x as Record<string, unknown> : {};

export const rewindTarget = (turn: unknown, reason: string) =>
  reason === "before_rewind" ? "just before the earlier rewind" : `the end of turn ${typeof turn === "number" ? turn : "?"}`;

/** Lines added and removed in a unified diff or a bare +/- hunk. */
export function diffCounts(diff: string, change = "") {
  let added = 0, removed = 0;
  // A created or deleted file may arrive as the bare file text (no hunk markers): every line then counts.
  const whole = /^(add|added|create|created)$/i.test(change) ? "add" : /^(delete|deleted|remove|removed)$/i.test(change) ? "delete" : "";
  if (whole && diff && !diff.split("\n").some((line) => line.startsWith("@@"))) {
    const lines = diff.split("\n");
    if (lines.at(-1) === "") lines.pop();
    return whole === "add" ? { added: lines.length, removed: 0 } : { added: 0, removed: lines.length };
  }
  for (const line of diff.split("\n")) {
    if (line.startsWith("+++") || line.startsWith("---")) continue;
    if (line.startsWith("+")) added++;
    else if (line.startsWith("-")) removed++;
  }
  return { added, removed };
}

/** Provider stream bookkeeping (deltas and markers): kept in the recorded data, never shown. */
export const STREAM_NOISE = new Set(["content_block_start", "content_block_stop", "content_block_delta", "thinking_tokens", "signature_delta",
  "thinking_delta", "text_delta", "input_json_delta", "citations_delta", "message_start", "message_delta", "message_stop", "ping", "stream_event",
  "command_lifecycle", "mcpServer/startupStatus/updated", "mcpServer/oauthLogin/completed", "mcpServer/event/stream/notification"]);
const isNoise = (data: Record<string, unknown>) => [data.method, data.type, data.subtype, data.event].some(value => typeof value === "string" && STREAM_NOISE.has(value));

const eventName = (data: Record<string, unknown>) => [data.method, data.type, data.subtype, data.event].find((value): value is string => typeof value === "string" && ["rate_limit_event", "status"].includes(value));
const resetText = (value: unknown) => typeof value === "number" ? new Date(value < 1e12 ? value * 1000 : value).toLocaleString()
  : typeof value === "string" ? (Number.isNaN(Date.parse(value)) ? value : new Date(value).toLocaleString()) : "";
/** rate_limit_event and status are bookkeeping while fine, but a rejection, warning or error is shown as one warning line. */
function signalWarning(name: string, data: Record<string, unknown>): string | undefined {
  const info = object(data.rate_limit_info ?? data);
  const status = text(info.status ?? data.status).toLowerCase();
  if (name === "rate_limit_event") {
    if (!status || status === "allowed" || status === "ok") return undefined;
    const reset = resetText(info.resets_at ?? info.resetsAt ?? info.reset_at ?? info.resets);
    return (/warn/.test(status) ? "Rate limit warning" : "Rate limit reached") + (reset ? " · resets " + reset : "");
  }
  const error = text(data.error) || text(object(data.error).message) || (/error|fail/.test(status) ? status : "");
  return error ? "Status: " + error : undefined;
}

const PROVIDERS: Record<string, string> = { codex: "Codex", claude: "Claude", mock: "Mock" };
/** Codex's error categories (turn.failed `reason`) in plain words. */
const FAILURES: Record<string, (provider: string) => string> = {
  usageLimitExceeded: p => `${p} usage limit reached. Try again after it resets.`,
  rateLimitExceeded: p => `Too many requests to ${p}. Wait a moment, then try again.`,
  serverOverloaded: p => `${p} is overloaded. Try again in a moment.`,
  contextWindowExceeded: () => "This chat is too long for the model. Start a new session.",
  unauthorized: p => `${p} is not signed in. Sign in with the ${p} CLI, then try again.`,
  modelNotFound: () => "This model is not available to your account. Choose another model.",
  sessionBudgetExceeded: p => `${p} spending limit reached.`,
};
/** " Resets at <local time>.", with the date when it is not today; "" unless the value is plausible epoch seconds. */
function resetsAt(value: unknown) {
  if (typeof value !== "number" || !(value >= 1e9 && value < 1e11)) return "";
  const at = new Date(value * 1000);
  const time: Intl.DateTimeFormatOptions = { hour: "numeric", minute: "2-digit" };
  return " Resets at " + (at.toDateString() === new Date().toDateString() ? at.toLocaleTimeString([], time)
    : at.toLocaleString([], { month: "short", day: "numeric", ...time })) + ".";
}

const MARKERS: Record<string, string> = { "session.started": "Session started", "session.resumed": "Session resumed", "session.ended": "Session ended", "attachment.added": "Attachment added", "checkpoint.created": "Checkpoint created" };

function inputText(data: Record<string, unknown>) {
  const input = data.input ?? data.command ?? data.args;
  if (input === undefined || input === null || input === "") return "";
  return typeof input === "string" ? input : JSON.stringify(input, null, 2);
}

const count = new Intl.NumberFormat("en-US");
/** One muted line for a context update: "Context 48,114 / 258,400 (19%)" when tokens and window are known, else the plain details. */
function contextText(data: Record<string, unknown>, fallback: string) {
  const source = object(data.usage ?? data.context_usage ?? data.context);
  const fields = Object.keys(source).length ? source : data;
  const { tokens, window } = fields;
  if (typeof tokens === "number" && typeof window === "number" && window > 0)
    return `Context ${count.format(tokens)} / ${count.format(window)} (${Math.round(tokens / window * 100)}%)`;
  return fallback;
}

const USAGE_FIELD = /token|used|window|usage|context|size/i;
/** "name: n" details when a generic provider event is a usage report (numbers under a usage-like name), else undefined. */
function usageDetails(data: Record<string, unknown>): string[] | undefined {
  const source = object(data.usage ?? data.context_usage ?? data.context);
  const fields = Object.keys(source).length ? source : data;
  const found = Object.entries(fields).filter(([field, value]) => typeof value === "number" && (fields !== data || USAGE_FIELD.test(field)));
  return found.length ? found.map(([field, value]) => `${field.replaceAll("_", " ")}: ${value}`) : undefined;
}

/** One "Other events" group and one latest context line, both at the end of the turn; nothing is dropped. */
function tidy(turn: Turn) {
  const others = turn.items.flatMap(item => item.kind === "other" ? item.entries : []);
  const updates = turn.items.filter(item => item.kind === "context");
  if (!others.length && !updates.length) return;
  const latest = updates.at(-1);
  const merged = [...others, ...updates.slice(0, -1).map(item => ({ key: item.key, label: item.source, data: item.data }))]
    .sort((a, b) => (a.key ?? 0) - (b.key ?? 0));
  turn.items = turn.items.filter(item => item.kind !== "other" && item.kind !== "context");
  if (merged.length) turn.items.push({ kind: "other", key: merged[0].key ?? 0, entries: merged });
  if (latest) turn.items.push(latest);
}

export function timeline(events: Entry[]): Turn[] {
  let turn: Turn = { key: 0, items: [] };
  const turns = [turn];
  const tools = new Map<string, ToolItem>();
  const approvals = new Map<string, ApprovalItem>();
  let draft: TextItem | undefined;
  let thoughts: TextItem | undefined;
  // The operator's message is recorded before the turn starts, so it opens the next turn.
  let sent: Item | undefined;
  const seen = new Set<number>();
  let provider = "";
  // The current turn's rejected rate limit, if any.
  let rejected: Record<string, unknown> | undefined;
  const saved = new Map<number, Item>();
  const gather = (kind: "collapsed" | "other", key: number, label: string, data: Record<string, unknown>) => {
    const last = turn.items.at(-1);
    if (last?.kind === kind) last.entries.push({ key, label, data } as never);
    else turn.items.push({ kind, key, entries: [{ key, label, data }] } as Item);
  };
  for (const { sequence: key, kind, data } of events) {
    if (kind === "message.sent") {
      if (seen.has(key)) continue;
      seen.add(key);
      rejected = undefined;
      if (sent) turns.push(turn = { key: sent.key, items: [sent] });
      const attachments = Array.isArray(data.attachments) ? data.attachments.filter((a): a is string => typeof a === "string") : [];
      sent = { kind: "sent", key, text: text(data.text), images: Array.isArray(data.attachments) ? data.attachments.length : 0, attachments };
    } else if (kind === "turn.started") {
      turn = { key, number: turns.length, items: sent ? [sent] : [] };
      sent = undefined;
      turns.push(turn);
      draft = thoughts = rejected = undefined;
      tools.clear();
    } else if (kind === "message.delta" || kind === "message.completed") {
      if (!draft) {
        draft = { kind: "message", key, text: "" };
        turn.items.push(draft);
      }
      if (kind === "message.delta") draft.text += text(data.text);
      else {
        draft.text = text(data.text) || draft.text;
        draft = undefined;
      }
    } else if (kind === "reasoning.delta") {
      if (!thoughts) {
        thoughts = { kind: "reasoning", key, text: "" };
        turn.items.push(thoughts);
      }
      thoughts.text += text(data.text);
    } else if (kind === "tool.started" || kind === "tool.output" || kind === "tool.completed") {
      const id = text(data.call_id);
      let tool = id ? tools.get(id) : undefined;
      if (!tool) {
        tool = { kind: "tool", key, label: text(data.tool) || "Tool", summary: "", status: "Running", input: "", output: "" };
        // "other" and "mcp" are kind words, not a name: show the tool's own name (the summary) in plain words.
        if ((tool.label === "other" || tool.label === "mcp") && text(data.summary)) tool.label = text(data.summary);
        if (id) tools.set(id, tool);
        turn.items.push(tool);
      }
      if (kind === "tool.started") {
        tool.summary = tool.label === text(data.summary) ? "" : text(data.summary);
        // The adapters send only a summary (the command or path), so it doubles as the input.
        tool.input = inputText(data) || text(data.summary) || tool.input;
      }
      if (kind === "tool.output" || (kind === "tool.completed" && !tool.output)) {
        const part = kind === "tool.output" ? text(data.text) || text(data.output) : text(data.output);
        if (part && tool.output.length <= OUTPUT_LIMIT) {
          const output = [tool.output, part].filter(Boolean).join("\n");
          if (output.length > OUTPUT_LIMIT) tool.truncated = true;
          tool.output = output.length > OUTPUT_LIMIT ? output.slice(0, OUTPUT_LIMIT) + "\n[Output truncated]" : output;
        }
      }
      if (kind === "tool.completed") {
        tool.status = [text(data.status) || "Completed", text(data.reason)].filter(Boolean).join(" · ");
        if (typeof data.exit_code === "number") tool.exit = data.exit_code;
      }
    } else if (kind === "file.changed") {
      const diff = text(data.diff);
      turn.items.push({ kind: "file", key, path: text(data.path), change: text(data.change), diff, ...diffCounts(diff, text(data.change)) });
    } else if (kind === "plan.updated") {
      turn.items.push({ kind: "plan", key, data });
    } else if (kind === "approval.requested") {
      const id = text(data.request_id);
      const item: ApprovalItem = { kind: "approval", key, id, label: text(data.kind).replaceAll("_", " "), details: data.details };
      approvals.set(id, item);
      turn.items.push(item);
    } else if (kind === "approval.resolved") {
      const item = approvals.get(text(data.request_id));
      if (item) item.outcome = [text(data.decision), text(data.reason)].filter(Boolean).join(" · ");
    } else if (kind === "turn.completed" || kind === "turn.failed" || kind === "turn.interrupted") {
      // A turn that ends before turn.started (the provider failed right after the message was sent) still opens with that message.
      if (sent) {
        turns.push(turn = { key: sent.key, items: [sent] });
        sent = undefined;
        draft = thoughts = undefined;
        tools.clear();
      }
      turn.status = kind.slice(5) as Turn["status"];
      turn.outcome = [kind.slice(5), text(data.error)].filter(Boolean).join(" · ");
      if (kind === "turn.failed") {
        const reason = /^[A-Za-z0-9]{1,40}$/.test(text(data.reason)) ? text(data.reason) : "";
        const explain = reason.endsWith("SpendLimitExceeded") ? FAILURES.sessionBudgetExceeded : Object.hasOwn(FAILURES, reason) ? FAILURES[reason] : undefined;
        // The session's provider when known; otherwise the one that sends this signal.
        const name = (fallback: string) => Object.hasOwn(PROVIDERS, provider) ? PROVIDERS[provider] : fallback;
        if (rejected) turn.failure = `${name("Claude")} usage limit reached.${resetsAt(rejected.resets_at)}`;
        else if (explain) turn.failure = explain(name("Codex"));
        else if (reason) turn.outcome += " · " + reason;
      }
      rejected = undefined;
    } else if (kind === "attachment.uploaded") {
      turn.items.push({ kind: "notice", key, text: ["Image attached", text(data.name)].filter(Boolean).join(" · ") });
    } else if (kind in MARKERS || kind === "context.usage") {
      if (kind === "session.started" || kind === "session.resumed") provider = text(data.provider);
      const label = kind === "context.usage" ? (data.compacted === true ? "Context compacted" : "Context usage") : MARKERS[kind];
      const details = Object.entries(data).filter(([field, value]) => field !== "compacted" && (typeof value === "string" || typeof value === "number"))
        .map(([field, value]) => `${field.replaceAll("_", " ")}: ${value}`);
      const line = [label, ...details].join(" · ");
      if (kind === "context.usage" && data.compacted !== true) turn.items.push({ kind: "context", key, text: contextText(data, line), source: kind, data });
      else if (kind === "session.started" || kind === "session.resumed" || kind === "session.ended")
        // Lifecycle: one muted line; the provider, ids and mode stay on hover instead of a tall block.
        turn.items.push({ kind: "notice", key, text: label, tone: "lifecycle", ...(details.length ? { title: details.join(" · ") } : {}) });
      else turn.items.push({ kind: "notice", key, text: line });
    } else if (kind === "turn.checkpoint" && typeof data.checkpoint === "number") {
      const item: Item = { kind: "checkpoint", key, checkpoint: data.checkpoint, turn: typeof data.turn === "number" ? data.turn : 0, reason: text(data.reason) };
      saved.set(data.checkpoint, item);
      turn.items.push(item);
    } else if (kind === "workspace.rewound") {
      const before = typeof data.before === "number" ? saved.get(data.before) : undefined;
      if (before?.kind === "checkpoint") before.undoes = true;
      // The files of every turn after the one rewound to are undone.
      // Each rewind sets the picture afresh, so rewinding to an earlier point un-marks turns that an undone rewind had marked.
      if (typeof data.turn === "number") for (const earlier of turns) if (earlier.number !== undefined) earlier.undone = earlier.number > (data.turn as number);
      const target = typeof data.checkpoint === "number" && saved.get(data.checkpoint)?.kind === "checkpoint" ? (saved.get(data.checkpoint) as { reason: string }).reason : "";
      turn.items.push({ kind: "notice", key, text: `Files rewound to ${rewindTarget(data.turn, target)} · ${data.restored} restored · ${data.removed} removed. The agent still remembers the later turns.` });
    } else if (kind === "provider.other" && eventName(data)) {
      if (eventName(data) === "rate_limit_event" && data.status === "rejected") rejected = data;
      const warning = signalWarning(eventName(data)!, data);
      if (warning) turn.items.push({ kind: "notice", key, text: warning, tone: "warning" });
    } else if (kind === "provider.other" && isNoise(data)) {
      // Stream bookkeeping: not displayed.
    } else if (kind === "provider.other" && usageDetails(data)) {
      // Context-usage reports the provider sent as a generic event: the same compact line as context.usage.
      turn.items.push({ kind: "context", key, text: contextText(data, ["Context usage", ...usageDetails(data)!].join(" · ")), source: kind, data });
    } else if (kind === "provider.other") {
      gather("other", key, kind, data);
    } else if (kind === "session.cli") {
      gather("collapsed", key, kind, data);
    } else if (kind === "settings.changed") {
      const name = (value: unknown) => typeof value === "string" && value ? value[0].toUpperCase() + value.slice(1) : "";
      turn.items.push({ kind: "notice", key, tone: "lifecycle", text: ["Switched to " + (name(data.model) || "the default model"), typeof data.effort === "string" && data.effort ? data.effort + " effort" : "", name(data.mode) ? name(data.mode) + " mode" : ""].filter(Boolean).join(" · ") });
    } else if (kind === "session.warning") {
      turn.items.push({ kind: "notice", key, text: text(data.text) || "Session warning", tone: "warning", ...(data.code === "full_access" ? { sticky: true } : {}) });
    } else {
      // Nothing is dropped silently: a kind with no rendering is kept under one collapsed line.
      gather("other", key, kind, data);
    }
  }
  if (sent) turns.push({ key: sent.key, items: [sent] });
  for (const group of turns) tidy(group);
  return turns.filter(group => group.items.length || group.number !== undefined);
}
