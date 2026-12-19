import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { jsonCall } from "../integrations/http";
import "../validation.css";

type Proposal = {
  id: string;
  label: string;
  kind: "test" | "build";
  state: "proposed" | "approved" | "rejected";
  check_name: string | null;
};
type Check = {
  name: string;
  kind: Proposal["kind"];
  program: string;
  args: string[];
  parser: string;
  timeout: number;
};
type Decision = { decision: "reject" } | { decision: "approve"; check: Check };
type Listing = { proposals: Proposal[] };

function ProposalRow({ proposal, busy, decide }: {
  proposal: Proposal;
  busy: boolean;
  decide: (decision: Decision) => void;
}) {
  const [open, setOpen] = useState(false);
  function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const name = String(fields.get("name")).trim();
    const program = String(fields.get("program")).trim();
    const args = String(fields.get("args")).split(/\r?\n/).filter(arg => arg.length > 0);
    const parser = String(fields.get("parser"));
    const timeout = Number(fields.get("timeout"));
    if (busy || !window.confirm(`Approve "${proposal.label}" with ${program} for future validation?`)) return;
    decide({ decision: "approve", check: { name, kind: proposal.kind, program, args, parser, timeout } });
  }
  return <li>
    <div className="val-bar"><strong>{proposal.label}</strong> <span className="badge badge-neutral">{proposal.kind}</span></div>
    <div className="cluster"><button type="button" aria-expanded={open} disabled={busy} onClick={() => setOpen(!open)}>
      {open ? "Hide approval form for" : "Approve"} {proposal.label}
    </button>{" "}
    <button type="button" disabled={busy} onClick={() => {
      if (window.confirm(`Reject "${proposal.label}"?`)) decide({ decision: "reject" });
    }}>Reject {proposal.label}</button></div>
    {open && <form className="val-form" aria-label={`Approve ${proposal.label}`} onSubmit={approve}>
      <fieldset disabled={busy}>
        <legend>Operator-supplied command</legend>
        <label>Check name <input name="name" required /></label>
        <label>Absolute path to executable <input name="program" required maxLength={400} /></label>
        <label>Arguments (one per line) <textarea name="args" /></label>
        <label>Result parser <select name="parser" defaultValue="exit_code">
          <option value="exit_code">Exit code</option><option value="pytest">pytest</option>
          <option value="dotnet">.NET</option>
        </select></label>
        <label>Timeout (seconds) <input name="timeout" type="number" min={1} max={3600} defaultValue={300} required /></label>{" "}
        <button type="submit">Record approval for {proposal.label}</button>
      </fieldset>
    </form>}
  </li>;
}

export function Requirements({ projectId }: { projectId: string }) {
  const url = `/api/projects/${encodeURIComponent(projectId)}/validation-requirements`;
  const queryKey = [url];
  const client = useQueryClient();
  const listing = useQuery({
    queryKey, retry: false,
    queryFn: ({ signal }) => jsonCall<Listing>(url, {}, "GET", undefined, signal),
  });
  const write = useMutation({
    mutationFn: (action: { id: string; decision: Decision } | null): Promise<Listing | Proposal> => action
      ? jsonCall<Proposal>(`${url}/${encodeURIComponent(action.id)}/decision`, {}, "POST", action.decision)
      : jsonCall<Listing>(`${url}/discover`, {}, "POST"),
    onSuccess: async result => {
      await client.cancelQueries({ queryKey });
      if ("proposals" in result) client.setQueryData(queryKey, result);
      else client.setQueryData<Listing>(queryKey, current => current && ({
        proposals: current.proposals.map(proposal => proposal.id === result.id ? result : proposal),
      }));
    },
    onError: () => client.invalidateQueries({ queryKey }),
  });
  const proposed = listing.data?.proposals.filter(p => p.state === "proposed") ?? [];
  const approved = listing.data?.proposals.filter(p => p.state === "approved") ?? [];
  return <section className="panel" aria-label="Validation requirements">
    <h3>Validation requirements</h3>
    {listing.isError && <p className="error" role="alert">{listing.error.message} <button onClick={() => void listing.refetch()}>Retry</button></p>}
    {listing.isPending && <p className="muted" role="status">Loading validation requirements…</p>}
    {write.error && <p className="error" role="alert">{write.error.message}</p>}
    {write.isPending && <p className="muted" role="status">Saving validation requirements…</p>}
    {listing.data && <>
      <div className="toolbar"><button type="button" className="primary" disabled={write.isPending} onClick={() => {
        if (window.confirm("Discover and record validation requirement proposals for this project?")) write.mutate(null);
      }}>Discover requirements</button></div>
      <h4>Proposals</h4>
      {proposed.length ? <ul className="val-list">{proposed.map(proposal =>
        <ProposalRow key={proposal.id} proposal={proposal} busy={write.isPending}
          decide={decision => write.mutate({ id: proposal.id, decision })} />)}</ul> : <p className="empty">No pending proposals.</p>}
      <h4>Approved requirements</h4>
      {approved.length ? <ul className="val-list">{approved.map(proposal =>
        <li key={proposal.id}>{proposal.label} · {proposal.kind}{proposal.check_name && <> · <code>{proposal.check_name}</code></>}</li>)}</ul>
        : <p className="empty">No approved requirements.</p>}
    </>}
  </section>;
}
