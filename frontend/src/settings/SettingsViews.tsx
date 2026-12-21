import { AnalyticsPage } from "../Analytics";
import { SettingsPage } from "../Settings";
import { ValidationPage } from "../Validation";

export type SettingsView = "general" | "validation" | "analytics";

const views: [SettingsView, string][] = [["general", "General"], ["validation", "Validation"], ["analytics", "Analytics"]];

/* The switch at the top of Settings. Validation and Analytics need the chat backend and an active project
   (`ready`); General always works. The chosen view is the caller's, so it survives a project switch. */
export function SettingsViews({ view, onView, projectId, ready }: {
  view: SettingsView; onView: (view: SettingsView) => void; projectId?: string; ready: boolean;
}) {
  const shown = ready && projectId ? view : "general";
  return <>
    <div className="val-tabs" role="group" aria-label="Settings views">
      {views.map(([id, label]) => <button key={id} type="button" className="ghost" aria-pressed={shown === id}
        disabled={id !== "general" && !(ready && projectId)} onClick={() => onView(id)}>{label}</button>)}
    </div>
    {shown === "validation" ? <ValidationPage key={projectId} projectId={projectId!} />
      : shown === "analytics" ? <AnalyticsPage key={projectId} projectId={projectId!} />
      : <SettingsPage key={projectId ?? ""} projectId={projectId} />}
  </>;
}
