import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import "./add-project.css";

export type AddMode = "link" | "new";
type Template = { name: string; description: string };
type Preview = {
  path: string;
  exists: boolean;
  is_dir: boolean;
  git: { present: boolean; branch: string | null; clean: boolean | null } | null;
  files: number;
  refused_files: string[];
  marker: string | null;
  overlaps: string[];
  protected: boolean;
  problems: string[];
  token: string;
};

const headers = { "Content-Type": "application/json", "X-Void-Foundry": "local" };

// Plain-words text for each problem code the server can return.
export const PROBLEMS: Record<string, string> = {
  invalid_path: "Enter a full local folder path, like D:\\Projects\\MyGame (no network paths).",
  protected_location: "That location is protected. Only you can link it, by editing the project catalog.",
  secret_name: "The folder name looks like it holds a secret.",
  unknown_template: "That template does not exist.",
  not_found: "That folder does not exist.",
  link: "That path goes through a shortcut (symlink or junction). Use the real folder path.",
  not_directory: "That path is a file, not a folder.",
  drive_root: "A whole drive cannot be a project. Choose a folder inside it.",
  overlap: "That folder overlaps Void Foundry, its workspace folder, or another project.",
  name_conflict: "A project with that name already exists.",
  exists: "A folder with that name already exists there.",
  git_invalid: "The folder's .git is not a normal Git repository.",
  no_git: "This folder has no Git history yet.",
  no_marker: "The folder has no README.md, package.json, pyproject.toml or project.godot to identify it.",
  refused_files: "Some files look like secrets or are too large to save in a first commit.",
  foundry_checkout: "This folder is a copy of Void Foundry's own code (or a shallow clone of it) and cannot be added as a project. Use a full clone.",
  too_large: "This folder has too much data to check (over 512 MB of files). Pick a smaller folder or add a .gitignore for large files.",
  git_failed: "Git could not save the first commit.",
  catalog_changed: "The project list changed on disk. Run the preview again.",
  preview_changed: "The folder or the settings changed after the preview. Run the preview again.",
  preview_required: "Run the preview first.",
  git_appeared: "A Git repository appeared in the folder while it was being added. Nothing was changed. Run the preview again.",
  too_many_files: "The folder has too many files for a first commit.",
  not_confirmed: "Tick the confirmation box.",
  invalid_project: "The project settings were refused. Check the fields.",
};
const problemText = (code: string) => PROBLEMS[code] ?? `The folder cannot be added (${code}).`;

class ApiError extends Error {
  codes: string[];
  refused: string[];
  constructor(message: string, codes: string[] = [], refused: string[] = []) {
    super(message);
    this.codes = codes;
    this.refused = refused;
  }
}
async function post(path: string, body: object) {
  const r = await fetch("/api/projects/" + path, { method: "POST", headers, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = data?.detail;
    const code = typeof d?.code === "string" ? d.code : undefined;
    const files: string[] = Array.isArray(d?.files) ? d.files : [];
    const text = code && PROBLEMS[code] ? PROBLEMS[code] : typeof d?.detail === "string" ? d.detail
      : typeof d === "string" ? d : "Check the required fields and limits.";
    throw new ApiError(text, code ? [code] : [], files);
  }
  return data;
}

const slug = (s: string) => s.trim().toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^[^a-z0-9]+|-+$/g, "").slice(0, 80);
const lastSegment = (p: string) => p.trim().replace(/[\\/]+$/, "").split(/[\\/]/).pop() ?? "";
const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), [href], [tabindex]:not([tabindex="-1"])';

export function AddProject({ initialMode, onClose, onAdded }: {
  initialMode: AddMode;
  onClose: () => void;
  onAdded: (id: string) => void | Promise<void>;
}) {
  const [mode, setMode] = useState<AddMode>(initialMode);
  const [path, setPath] = useState("");
  const [parent, setParent] = useState("");
  const [nameEdit, setNameEdit] = useState<string | null>(null);
  const [folderEdit, setFolderEdit] = useState<string | null>(null);
  const [template, setTemplate] = useState("");
  const [execution, setExecution] = useState(true);
  const [providers, setProviders] = useState({ claude: true, codex: true });
  const [preview, setPreview] = useState<Preview | null>(null);
  const [gitSetup, setGitSetup] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState("");
  const [refused, setRefused] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  // Which preview request is current. Anything that changes an input moves it on, so a slow answer
  // for an earlier folder or setting is dropped instead of being shown as the current one.
  const latest = useRef(0);
  const templates = useQuery<Template[]>({
    queryKey: ["project-templates"], retry: false,
    queryFn: async () => (await fetch("/api/projects/templates", { headers })).json(),
  });
  const list = Array.isArray(templates.data) ? templates.data : [];

  const defaultName = mode === "link" ? lastSegment(path) : "";
  const name = nameEdit ?? defaultName;
  const folder = folderEdit ?? slug(name);
  const chosen = (["claude", "codex"] as const).filter(p => providers[p]);
  const noGit = !!preview && !preview.git?.present;
  const needsGit = mode === "new" || noGit;

  // Any change to the inputs makes an earlier preview stale.
  const reset = () => { latest.current += 1; setBusy(false); setPreview(null); setConfirm(false); setGitSetup(false); setError(""); setRefused([]); };
  const body = (confirmed: boolean, git = gitSetup, token?: string) => ({
    mode, name: name.trim(),
    ...(mode === "link" ? { path: path.trim() } : { parent: parent.trim(), folder: folder.trim() }),
    init_git: mode === "new" ? true : git,
    execution, providers: chosen,
    ...(template ? { template } : {}),
    confirmed,
    ...(token ? { preview_token: token } : {}),
  });
  const ready = name.trim() && chosen.length > 0 && (mode === "link" ? path.trim() : parent.trim() && folder.trim());

  useEffect(() => {
    const first = box.current?.querySelector<HTMLElement>("input");
    const previous = document.activeElement;
    first?.focus();
    return () => { if (previous instanceof HTMLElement) previous.focus(); };
  }, []);
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") { e.stopPropagation(); onClose(); return; }
    if (e.key !== "Tab" || !box.current) return;
    const items = Array.from(box.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && (document.activeElement === first || !box.current.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };

  const run = async (git = gitSetup) => {
    const mine = ++latest.current;
    setBusy(true); setError(""); setRefused([]);
    try {
      const result = await post("register/preview", body(false, git));
      if (mine !== latest.current) return;
      setPreview(result);
      setConfirm(false);
    } catch (e) {
      if (mine !== latest.current) return;
      setPreview(null);
      setError(e instanceof Error ? e.message : "Preview failed");
    } finally { if (mine === latest.current) setBusy(false); }
  };
  const blocking = preview ? preview.problems.filter(c => c !== "no_git") : [];
  const blocked = !!preview && (blocking.length > 0 || preview.refused_files.length > 0 || preview.protected
    || preview.overlaps.length > 0 || (mode === "link" && (!preview.exists || !preview.is_dir)) || (mode === "new" && preview.exists));
  const canAdd = !!preview && !blocked && confirm && (!noGit || mode === "new" || gitSetup) && !busy;
  const add = async () => {
    setBusy(true); setError(""); setRefused([]);
    try {
      const result = await post("register", body(true, gitSetup, preview?.token));
      await onAdded(result.id);
      onClose();
    } catch (e) {
      if (e instanceof ApiError) { setError(e.message); setRefused(e.refused); } else setError("Request failed");
      setBusy(false);
    }
  };

  const tab = (m: AddMode, label: string) =>
    <button type="button" role="tab" id={"ap-tab-" + m} aria-selected={mode === m} aria-controls="ap-panel"
      onClick={() => { setMode(m); reset(); }}>{label}</button>;

  return <div className="ap-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="ap-dialog" role="dialog" aria-modal="true" aria-labelledby="ap-title" ref={box} onKeyDown={onKey}>
      <h2 id="ap-title">Add a project</h2>
      <div role="tablist" aria-label="How to add">{tab("link", "Link folder")}{tab("new", "New project")}</div>
      <form id="ap-panel" role="tabpanel" aria-labelledby={"ap-tab-" + mode} onSubmit={e => { e.preventDefault(); void (preview ? (canAdd && add()) : (ready && run())); }}>
        {mode === "link" ? <>
          <label htmlFor="ap-path">Folder path
            <input id="ap-path" value={path} placeholder="D:\Projects\my-game" onChange={e => { setPath(e.target.value); reset(); }} />
          </label>
          <label htmlFor="ap-name">Project name
            <input id="ap-name" value={name} onChange={e => { setNameEdit(e.target.value); reset(); }} />
          </label>
        </> : <>
          <label htmlFor="ap-name">Project name
            <input id="ap-name" value={name} onChange={e => { setNameEdit(e.target.value); reset(); }} />
          </label>
          <label htmlFor="ap-parent">Parent folder
            <input id="ap-parent" value={parent} placeholder="D:\Projects" onChange={e => { setParent(e.target.value); reset(); }} />
          </label>
          <label htmlFor="ap-folder">Folder name
            <input id="ap-folder" value={folder} onChange={e => { setFolderEdit(e.target.value); reset(); }} />
          </label>
        </>}
        <label>Template (optional)
          <select value={template} onChange={e => { setTemplate(e.target.value); reset(); }}>
            <option value="">None</option>
            {list.map(t => <option key={t.name} value={t.name}>{t.name}</option>)}
          </select>
        </label>
        <label className="ap-check"><input type="checkbox" checked={execution}
          onChange={e => { setExecution(e.target.checked); reset(); }} /> Let Claude / Codex work in this project</label>
        <fieldset>
          <legend>Providers</legend>
          {(["claude", "codex"] as const).map(p =>
            <label key={p} className="ap-check"><input type="checkbox" checked={providers[p]}
              onChange={e => { setProviders({ ...providers, [p]: e.target.checked }); reset(); }} /> {p === "claude" ? "Claude" : "Codex"}</label>)}
          {chosen.length === 0 && <small>Choose at least one provider.</small>}
        </fieldset>

        {!preview && <button type="submit" disabled={busy || !ready}>{busy ? "Checking…" : "Preview"}</button>}

        {preview && <section aria-label="Preview" className="ap-preview">
          <p><code>{preview.path}</code></p>
          <ul>
            <li>{preview.git?.present
              ? `Git repository on branch ${preview.git.branch ?? "unknown"}, ${preview.git.clean === null ? "status unknown" : preview.git.clean ? "clean" : "with uncommitted changes"}`
              : mode === "new" ? "A new folder with its own Git history will be created" : "No Git yet"}</li>
            <li>{preview.files} {preview.files === 1 ? "file" : "files"}</li>
            {preview.marker && <li>Identified by {preview.marker}</li>}
          </ul>
          {preview.overlaps.length > 0 && <div><p>Overlaps:</p><ul aria-label="Overlapping projects">{preview.overlaps.map((o, i) => <li key={i}><code>{o}</code></li>)}</ul></div>}
          {preview.refused_files.length > 0 && <div><p>These files cannot go into a first commit:</p>
            <ul aria-label="Refused files">{preview.refused_files.map((f, i) => <li key={i}><code>{f}</code></li>)}</ul></div>}
          {preview.problems.filter(c => c !== "no_git" && c !== "refused_files").map(c => <p key={c} role="alert" className="error">{problemText(c)}</p>)}
          {noGit && mode === "link" && <label className="ap-check"><input type="checkbox" checked={gitSetup}
            onChange={e => { setGitSetup(e.target.checked); void run(e.target.checked); }} /> Set up Git and save the current files as a first commit</label>}
          {!blocked && <label className="ap-check"><input type="checkbox" checked={confirm}
            onChange={e => setConfirm(e.target.checked)} /> I confirm adding this project{execution ? " with agents allowed to work in it" : " with agents not allowed to work in it"}</label>}
          <div className="ap-actions">
            <button type="button" onClick={() => void run(gitSetup)} disabled={busy}>Preview again</button>
            <button type="submit" disabled={!canAdd}>{busy ? "Adding…" : "Add project"}</button>
          </div>
        </section>}

        {error && <p role="alert" className="error">{error}</p>}
        {refused.length > 0 && <ul aria-label="Refused files">{refused.map((f, i) => <li key={i}><code>{f}</code></li>)}</ul>}
      </form>
      <div className="ap-actions"><button type="button" onClick={onClose}>Cancel</button></div>
    </div>
  </div>;
}
