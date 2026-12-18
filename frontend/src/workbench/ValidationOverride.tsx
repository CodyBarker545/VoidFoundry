import { useEffect, useState } from "react";
import { HttpError, jsonCall } from "../integrations/http";

export type WorkbenchValidation = {
  state: "running" | "passed" | "regression" | "failed" | "overridden" | "missing";
  revision: string; attempt: number | null; moved_from: string | null;
  override: { revision: string; decided_by: string; reason: string; created_at: string } | null;
};
const LABEL: Record<WorkbenchValidation["state"], string> = {
  running: "Validation is running", passed: "Validation passed", regression: "Validation passed, regressions need acceptance",
  failed: "Validation failed", overridden: "Merge without validation recorded", missing: "No validation for this commit",
};

/** Validation of the workbench branch's current commit, "Validate this branch", and the narrow override. */
export function ValidationStatus({ url, validation, busy, refresh }: {
  url: string; validation: WorkbenchValidation; busy: boolean; refresh: () => Promise<void>;
}) {
  const [reason, setReason] = useState("");
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const rev = validation.revision;
  useEffect(() => {
    if (validation.state !== "running") return;
    const timer = setTimeout(() => void refresh(), 1000);
    return () => clearTimeout(timer);
  }, [validation, refresh]);

  async function post(path: string, data: unknown) {
    setWorking(true);
    setError("");
    try {
      await jsonCall(`${url}${path}`, {}, "POST", data);
      setOpen(false);
      setReason("");
    } catch (e) {
      setError((e as Error).message);
      if (!(e instanceof HttpError) || e.status === 409) await refresh();
    } finally {
      setWorking(false);
    }
    await refresh();
  }
  const blocked = busy || working;
  const canOverride = validation.state === "missing";
  return <section aria-label="Branch validation">
    <p>Validation of <code>{rev}</code>: {LABEL[validation.state]}</p>
    {validation.state === "missing" && validation.moved_from &&
      <p>Evidence or an override was for <code>{validation.moved_from}</code>; the branch has changed.</p>}
    {validation.override && <p>Override by {validation.override.decided_by} for <code>{validation.override.revision}</code>: {validation.override.reason}</p>}
    <button type="button" disabled={blocked || validation.state === "running"}
      onClick={() => void post("/validate", { revision: rev })}>Validate this branch</button>
    {canOverride && <button type="button" disabled={blocked} onClick={() => setOpen(!open)}>Override (merge without validation)</button>}
    {open && canOverride && <form onSubmit={e => { e.preventDefault(); void post("/validation-override", { revision: rev, reason: reason.trim() }); }}>
      <p>This binds to commit <code>{rev}</code> only. It expires if the branch changes. It does not replace a failed or running validation, a required review or change approval.</p>
      <label>Reason <textarea value={reason} maxLength={500} onChange={e => setReason(e.target.value)} /></label>
      <button type="submit" disabled={blocked || !reason.trim()}>Record override</button>
    </form>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
