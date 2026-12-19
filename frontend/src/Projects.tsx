import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import "./projects.css";
import { badge } from "./validation/badge";
import { ConfigPanel } from "./projects/ConfigPanel";

type Member = { key: string; responsibilities?: string; addendum?: string; preference?: string | null };
type Requirement = {key:string; summary:string; category:string; status:string; citation:string; owner:string};
type Item = {key:string; title:string; kind:string; acceptance:string[]; requirements:string[]; dependencies:string[]};
type Part<T> = {
  version:number; fingerprint:string; state:string; outdated:boolean; body:{items:T[]; recommendation?:string};
  history:{version:number; changes:string[]; body:object}[];
};
type Review = {
  parts:{requirements?:Part<Requirement>; roadmap?:Part<Item>; team?:Part<Member>;
    configuration?:Pick<Part<Item>,"fingerprint"|"state"|"outdated">};
  roles:Record<string,string>; suggestion:string[]; affected_roles:string[];
  inventory:{stack?:string[]; tests?:string[]; folders?:string[]; entries?:number; addenda?:Record<string,Member>};
  advice?:{tools:string[]; validation:string[]; size:string; risks:string[]; disciplines:string[]};
  questions:{kind:string;question:string;references:string[]}[];
  sources:string[]; sections:{citation:string;stale:boolean}[]; providers:string[]; kind:string;
  jobs:{id:string; kind:string; provider:string; state:string; usage:Record<string,number>|null}[];
  links:{item:string; task:string; plan_version:string}[]; affected:string[]; stale:string[]; uncovered:string[];
  affected_tasks:{plan_version:string;task:string}[];
  plans:{id:string; version:number; objective:string; tasks:string[]}[];
};
type Submit = (path:string, body:object)=>Promise<void>;
const headers = {"Content-Type":"application/json","X-Void-Foundry":"local"};
async function api(path:string, body?:object) {
  const r = await fetch("/api/projects/" + path, {headers, method:body?"POST":"GET",
    body:body ? JSON.stringify(body) : undefined});
  const data = await r.json();
  if (!r.ok) throw Error(typeof data.detail === "string" ? data.detail : "Check the required fields and limits.");
  return data;
}

type Template = {name:string; description:string; hash:string; sets:Record<string,unknown>};
const show=(v:unknown)=>Array.isArray(v)?v.join(", "):typeof v==="object"&&v?Object.entries(v).map(([k,x])=>k+" "+x).join(", "):String(v);

function Intake({submit}:{submit:Submit}) {
  const templates=useQuery<Template[]>({queryKey:["project-templates"],queryFn:()=>api("templates"),retry:false});
  const [template,setTemplate] = useState("");
  const list=Array.isArray(templates.data)?templates.data:[];
  const chosen=list.find(t=>t.name===template);
  const [mode,setMode] = useState("register");
  const [kind,setKind] = useState("concept");
  const [name,setName] = useState("");
  const [text,setText] = useState("");
  return <>
    <details><summary>Register or create a project</summary>
      <form onSubmit={e=>{
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        void submit("register",{mode,name:data.get("name"),folder:data.get("folder"),
          marker:data.get("marker") || (chosen ? undefined : "README.md"),
          ...(chosen ? {template:chosen.name} : {}),confirmed:data.has("confirm")});
      }}>
        <select aria-label="Registration mode" value={mode} onChange={e=>setMode(e.target.value)}>
          <option value="register">Existing Git checkout</option><option value="create">New empty folder</option>
        </select>
        <select aria-label="Project template" value={template} onChange={e=>setTemplate(e.target.value)}>
          <option value="">None</option>
          {list.map(t=><option key={t.name} value={t.name}>{t.name}</option>)}
        </select>
        {chosen && <section aria-label="Template preview">
          <p>{chosen.description}</p>
          <ul>{Object.entries(chosen.sets).map(([k,v])=><li key={k}>{k}: {show(v)}</li>)}</ul>
          <small>Templates never grant permissions. Your fields below override template values.</small>
        </section>}
        <input name="name" required placeholder="Project name"/>
        <input name="folder" required placeholder="Folder under VF_PROJECTS_PARENT"/>
        {mode==="register" && <input name="marker" defaultValue={chosen ? "" : "README.md"} key={template}
          placeholder={chosen ? String(chosen.sets.marker ?? "README.md") : undefined} aria-label="Repository marker"/>}
        <label><input required type="checkbox" name="confirm"/> Confirm {mode === "create" ? "folder creation and " : ""}registration with all permissions off</label>
        <button>Confirm registration</button>
      </form>
    </details>
    <form onSubmit={e=>{e.preventDefault();void submit("documents",{kind,name:kind==="concept"?"concept.txt":name,
      text:kind==="repository"?null:text,approved:true});}}>
      <select aria-label="Source type" value={kind} onChange={e=>{setKind(e.target.value);setName("");setText("");}}>
        <option value="concept">Written concept</option><option value="repository">Repository file</option>
        <option value="upload">Local text file</option>
      </select>
      {kind==="repository" && <input required value={name} placeholder="docs/design.md" onChange={e=>setName(e.target.value)}/>}
      {kind==="upload" && <input required type="file" accept=".md,.txt" onChange={async e=>{
        const file=e.target.files?.[0];
        setText("");setName("");
        if(file && file.size<=262144){setName(file.name);setText(await file.text());}
      }}/>}
      {kind!=="repository" && <textarea aria-label="Source text" rows={4} required maxLength={65536}
        placeholder="Describe the project, constraints and open decisions. Omit sensitive information."
        value={text} onChange={e=>setText(e.target.value)}/>}
      <button disabled={kind!=="repository" && (!text.trim() || text.length>65536)}>Approve source</button>
      <small>Approved text is stored locally and may enter provider prompts. Markdown or text up to 65,536 characters.</small>
    </form>
  </>;
}

function Panel({name,part,children}:{name:string;part:{version:number;state:string};children:ReactNode}) {
  return <section>
    <h3>{name} · v{part.version} <span className={badge(part.state)}>{part.state}</span></h3>
    {children}
  </section>;
}

export default function Projects({project,select}:{project:{id:string;name:string};select:(id:string)=>void}) {
  const base=project.id+"/";
  const query=useQuery<Review>({queryKey:["intelligence",project.id],queryFn:()=>api(base+"intelligence"),retry:false});
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [provider,pick]=useState("");
  const view=query.data;
  const submit:Submit=async(path,body)=>{
    setBusy(true);setError("");
    try {
      const result=await api(path==="register"?path:base+path,body);
      if(path==="register") select(result.id);
    } catch(e){setError(e instanceof Error?e.message:"Request failed");}
    finally {await query.refetch();setBusy(false);}
  };
  if(!view) return <p className={query.isError?"error":"muted"}>{query.isError?"Project review unavailable":"Loading project…"}</p>;
  const {requirements:req,roadmap:map}=view.parts;
  const {inventory,advice}=view;
  return <fieldset className="studio" disabled={busy}>
    <h2>{project.name}</h2>
    {error && <p role="alert">{error}</p>}
    {busy && <p role="status">Processing request…</p>}
    <section><h3>Knowledge sources</h3>
      <Intake submit={submit}/>
      <p>{view.sources.join(" · ") || "No approved sources"}</p>
      <details><summary>Section freshness</summary>
        {view.sections.map(s=><small key={s.citation}>{s.stale?"Needs review":"Analyzed"} · {s.citation}</small>)}
      </details>
      <div className="actions">
        <button onClick={()=>void submit("refresh",{})}>Refresh locally</button>
        <select aria-label="Analysis provider" value={provider || view.providers[0] || ""} onChange={e=>pick(e.target.value)}>
          {!view.providers.length && <option value="">Conversation disabled</option>}
          {view.providers.map(p=><option key={p} value={p}>{p==="mock"?"Mock · test only":p}</option>)}
        </select>
        {["analyze",map?"revise":"roadmap"].map(kind=><button key={kind}
          disabled={!view.providers.length || (kind!=="analyze" && !req)}
          onClick={()=>void submit("jobs",{kind,provider:provider || view.providers[0]})}>
          {kind==="analyze"?"Analyze changes":map?"Revise affected items":"Generate roadmap"}</button>)}
      </div>
      <small>Each job can send one request to the selected provider. Approvals grant no execution rights.</small>
      <details><summary>Recent jobs and usage{view.jobs.length ? " · Last job " + view.jobs[0].state : ""}</summary>
        {view.jobs.map(j=><p key={j.id}>{j.kind} · {j.provider} · {j.state} · {j.usage?JSON.stringify(j.usage):"No usage reported"}</p>)}</details>
    </section>
    {advice && <section><h3>{view.kind} · {advice.size} · {inventory.entries} entries scanned</h3>
      <p>Stack · {inventory.stack?.join(", ") || "Undetected"} · {inventory.folders?.join(", ")}</p>
      <p>Disciplines · {advice.disciplines.join(", ")} · Risks · {advice.risks.join(", ") || "None flagged"}</p>
      <p>Suggested tools · {advice.tools.join(", ")}</p><p>Validation · {advice.validation.join(", ")}</p>
      <p>{req?.body.recommendation}</p>
      {view.questions.map((q,i)=><p key={i} className="notice">{q.kind} · {q.question} {q.references.join(", ")}</p>)}
    </section>}
    {req && <Panel key={"r"+req.version} name="requirements" part={req}>
      {Array.from(new Set(req.body.items.map(i=>i.category))).map(category=><div key={category}><h4>{category}</h4>
        {req.body.items.filter(i=>i.category===category).map(i=><div className="record" key={i.key}>
          <strong>{i.key} · {i.summary}</strong><small>{i.owner} · {i.status} {view.stale.includes(i.key)?"· Stale":""}</small>
          <small>{i.citation}</small>
          {i.status!=="confirmed" && <button onClick={()=>void submit("edit",{part:"requirements",version:req.version,
            upsert:[{...i,status:"confirmed"}]})}>Confirm {i.key}</button>}
        </div>)}</div>)}
    </Panel>}
    {map && <Panel key={"m"+map.version} name="roadmap" part={map}>
      {!!view.uncovered.length && <p className="notice">Missing roadmap links · {view.uncovered.join(", ")}</p>}
      {map.body.items.map(i=><div className="record" key={i.key}>
        <strong>{i.kind} · {i.key} · {i.title}</strong> {view.affected.includes(i.key) && <span className="badge badge-warning">Affected</span>}
        <p>{i.requirements.join(", ")} · Depends on {i.dependencies.join(", ") || "nothing"}</p>
        {i.acceptance.map((a,n)=><p key={n}>✓ {a}</p>)}
        {view.links.filter(l=>l.item===i.key).map(l=><small key={l.plan_version+l.task}>Linked task · {l.task} · {l.plan_version}</small>)}
        {!!view.plans.length && <select value="" aria-label={"Link task to "+i.key} onChange={e=>{
          if(e.target.value) void submit("trace",{item:i.key,...JSON.parse(e.target.value)});
        }}><option value="">Link plan task…</option>{view.plans.flatMap(p=>p.tasks.map(task=>
          <option key={p.id+task} value={JSON.stringify({plan_version:p.id,task})}>{p.objective} v{p.version} · {task}</option>))}</select>}
      </div>)}
      {view.affected_tasks.map(t=><p className="notice" key={t.plan_version+t.task}>Affected task · {t.task}</p>)}
    </Panel>}
    <ConfigPanel projectId={project.id} view={view} refresh={()=>query.refetch()}/>
  </fieldset>;
}
