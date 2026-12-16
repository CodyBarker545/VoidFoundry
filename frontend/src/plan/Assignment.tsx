import { useId } from "react";

export type AssignmentChoice = { provider: string; model: string | null };
export type TaskAssignment = AssignmentChoice & {
  source: "binding" | "approved" | "preference" | "default";
  editable: boolean;
};

const MODEL_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;

export function assignmentProblem(choice: AssignmentChoice, providers: string[]) {
  if (!providers.includes(choice.provider)) return "Choose an allowed provider.";
  if (choice.model !== null && !MODEL_PATTERN.test(choice.model)) {
    return "Use 1–64 characters, starting with a letter or digit. Use only letters, digits, dots, underscores, colons, and hyphens.";
  }
  return "";
}

export function AssignmentSummary({ assignment, error }: { assignment: TaskAssignment; error?: string }) {
  return <span className="task-assignment-summary">
    <span>{assignment.provider} / {assignment.model ?? "provider default"}</span>
    <small className="tag">{assignment.source}</small>
    {assignment.source === "binding" && <small>Locked by operator binding</small>}
    {error && <small role="alert" className="assignment-error">{error}</small>}
  </span>;
}

export default function Assignment({ title, assignment, allowedProviders, draft, disabled, onChange }: {
  title: string; assignment: TaskAssignment; allowedProviders: string[]; draft?: AssignmentChoice; disabled: boolean;
  onChange: (choice?: AssignmentChoice) => void;
}) {
  const id = useId();
  const providerId = id + "-provider";
  const modelId = id + "-model";
  const errorId = id + "-error";
  if (!assignment.editable || assignment.source === "binding") return null;

  const allowed = !draft || allowedProviders.includes(draft.provider);
  const problem = draft ? assignmentProblem(draft, allowedProviders) : "";
  const { provider, model } = assignment;
  return <div className="task-assignment-controls">
    <button type="button" className="ghost" aria-expanded={!!draft} aria-controls={draft ? id : undefined} disabled={disabled}
      onClick={() => onChange(draft ? undefined : { provider, model })}>{draft ? "Cancel edit" : "Edit"}</button>
    {draft && <div id={id} className="task-assignment-editor">
      <label htmlFor={providerId}>Provider for {title}</label>
      <select id={providerId} value={allowed ? draft.provider : ""} disabled={disabled}
        aria-invalid={!allowed} aria-describedby={!allowed ? errorId : undefined}
        onChange={e => onChange({ ...draft, provider: e.target.value })}>
        {!allowed && <option value="" disabled>Choose a provider</option>}
        {allowedProviders.map(provider => <option key={provider} value={provider}>{provider}</option>)}
      </select>
      <label htmlFor={modelId}>Model for {title}</label>
      <input id={modelId} type="text" value={draft.model ?? ""} placeholder="Provider default" disabled={disabled}
        aria-invalid={allowed && !!problem} aria-describedby={allowed && problem ? errorId : undefined}
        onChange={e => onChange({ ...draft, model: e.target.value || null })} />
      {problem && <small id={errorId} role="alert" className="assignment-error">{problem}</small>}
    </div>}
  </div>;
}
