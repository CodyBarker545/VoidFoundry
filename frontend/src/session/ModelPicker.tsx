import { useState } from "react";

// Compact model / effort / mode chips for one session. Mounted in the chat panel by a follow-up ticket.
export type PickerModel = { id: string | null; label?: string; modes: string[] };
export type PickerOptions = { efforts: string[]; models: PickerModel[] };
export type PickerSession = {
  id: string; model: string | null; effort: string | null; mode: string; state: string; running: boolean;
};
type Change = { model?: string | null; effort?: string | null; mode?: string };

const MODE_NAMES: Record<string, string> = { plan: "Plan", ask: "Ask", auto: "Auto" };

export function ModelPicker({ projectId, session, options, onChanged }: {
  projectId: string; session: PickerSession; options: PickerOptions | undefined; onChanged: () => void;
}) {
  const [open, setOpen] = useState<"model" | "effort" | "mode" | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const locked = session.running || session.state !== "active" || busy;
  const models = options?.models ?? [];
  const current = models.find(m => m.id === session.model);
  const modes = Array.from(new Set(models.flatMap(m => m.modes)));
  const choices = {
    model: models.map(m => ({ value: m.id, label: m.label ?? m.id ?? "Provider default" })),
    effort: [{ value: null, label: "Provider default" }, ...(options?.efforts ?? []).map(e => ({ value: e, label: e }))],
    mode: modes.map(m => ({ value: m, label: MODE_NAMES[m] ?? m })),
  };
  const shown = {
    model: current?.label ?? session.model ?? "Provider default",
    effort: session.effort ? session.effort + " effort" : "Default effort",
    mode: MODE_NAMES[session.mode] ?? session.mode,
  };

  async function choose(change: Change) {
    setOpen(null);
    setError("");
    setBusy(true);
    try {
      const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(session.id)}/settings`, {
        method: "PATCH", cache: "no-store",
        headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
        body: JSON.stringify(change),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null) as { detail?: unknown } | null;
        const detail = body?.detail;
        const message = typeof detail === "string" ? detail
          : detail && typeof detail === "object" && typeof (detail as { detail?: unknown }).detail === "string" ? (detail as { detail: string }).detail : "";
        setError(message || "The change was refused.");
        return;
      }
      onChanged();
    } catch {
      setError("The change could not be sent.");
    } finally {
      setBusy(false);
    }
  }

  return <div className="model-picker" role="group" aria-label="Session settings">
    {(["model", "effort", "mode"] as const).map(key => <span key={key} className="mp-chip">
      <button type="button" aria-haspopup="listbox" aria-expanded={open === key} disabled={locked || !choices[key].length}
        title={session.running ? "Wait for the current turn to finish" : session.state !== "active" ? "This session has ended" : undefined}
        onClick={() => setOpen(open === key ? null : key)}>{shown[key]}</button>
      {open === key && <ul role="listbox" aria-label={key}>
        {choices[key].map(choice => <li key={choice.value ?? ""} role="option" aria-selected={
          key === "model" ? choice.value === session.model : key === "effort" ? choice.value === session.effort : choice.value === session.mode}>
          <button type="button" onClick={() => void choose({ [key]: choice.value } as Change)}>{choice.label}</button>
        </li>)}
      </ul>}
    </span>)}
    {error && <p role="alert" className="mp-error">{error}</p>}
  </div>;
}
