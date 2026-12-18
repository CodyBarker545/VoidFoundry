import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import "./projects.css";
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

function Intake({submit}:{submit:Submit}) {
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
          marker:data.get("marker") || "README.md",confirmed:data.has("confirm")});
      }}>
        <select aria-label="Registration mode" value={mode} onChange={e=>setMode(e.target.value)}>
          <option value="register">Existing Git checkout</option><option value="create">New empty folder</option>
        </select>
        <input name="name" required placeholder="Project name"/>
        <input name="folder" required placeholder="Folder under VF_PROJECTS_PARENT"/>
        {mode==="register" && <input name="marker" defaultValue="README.md" aria-label="Repository marker"/>}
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

function Panel<T extends {key:string}>({name,part,children,submit,dirty=false}:{name:string;part:Part<T>;children:ReactNode;submit:Submit;dirty?:boolean}) {
  const [error,fail]=useState(false);
  const [editing,setEditing]=useState(false);
  return <section>
    <h3>{name} · v{part.version} <span>{part.state}</span></h3>
    {children}
    <details><summary>Version history</summary>{part.history.map(h=><details key={h.version}>
      <summary>v{h.version} · {h.changes.join(", ") || "Metadata revision"}</summary>
      <pre>{JSON.stringify(h.body,null,2)}</pre></details>)}</details>
    {name!=="team" && <details><summary>Edit proposal JSON</summary>
      <form onSubmit={e=>{
        e.preventDefault();
        try {
          const {items,...fields}=JSON.parse(String(new FormData(e.currentTarget).get("body")));
          const remove=part.body.items.filter(t=>!items.some((i:T)=>i.key===t.key)).map(t=>t.key);
          fail(false);
          void submit("edit",{...fields,part:name,version:part.version,upsert:items,remove});
        } catch {fail(true);}
      }}>
        <textarea name="body" rows={14} defaultValue={JSON.stringify(part.body,null,2)}
          onChange={e=>setEditing(e.target.value!==JSON.stringify(part.body,null,2))}/>
        <button type="reset" onClick={()=>{setEditing(false);fail(false);}}>Discard edits</button>
        <button>Save revision</button>{error && <span>Invalid JSON</span>}
      </form>
    </details>}
    <Decisions target={name} part={part} submit={submit} disabled={editing || dirty}/>
  </section>;
}

function Decisions({target,part,submit,disabled=false}:{target:string;part:{fingerprint:string;outdated:boolean};submit:Submit;disabled?:boolean}) {
  return <div className="actions">
    {["approved","rejected"].map(decision=><button key={decision} disabled={disabled || part.outdated}
      onClick={()=>void submit("decisions",{target,fingerprint:part.fingerprint,decision})}>
      {decision==="approved"?"Approve":"Reject"} {target}</button>)}
    {part.outdated && <span>Refresh or revise before deciding</span>}
  </div>;
}

function TeamEditor({view,submit}:{view:Review;submit:Submit}) {
  const team=view.parts.team!;
  const [members,set]=useState(team.body.items);
  function change(key:string, edits:Partial<Member>){
    set(members.map(m=>m.key===key?{...m,...edits}:m));
  }
  return <Panel name="team" part={team} submit={submit} dirty={JSON.stringify(members)!==JSON.stringify(team.body.items)}>
    <p>Suggested · {view.suggestion.map(k=>view.roles[k]).join(", ")}</p>
    {!!view.affected_roles.length && <p className="notice">Review roles · {view.affected_roles.join(", ")}</p>}
    <div className="gridRoles">{Object.entries(view.roles).map(([key,name])=>{
      const m=members.find(m=>m.key===key);
      return <div key={key}>
        <label><input type="checkbox" checked={!!m} disabled={key==="orchestrator"}
          onChange={()=>set(m?members.filter(i=>i.key!==key):[...members,view.inventory.addenda?.[key]??{key}])}/> {name}</label>
        {m && <details><summary>Responsibilities and addendum</summary>
          <textarea aria-label={name+" responsibilities"} placeholder="Responsibilities" maxLength={500}
            value={m.responsibilities??""} onChange={e=>change(key,{responsibilities:e.target.value})}/>
          <textarea aria-label={name+" addendum"} placeholder="Project guidance" maxLength={1000}
            value={m.addendum??""} onChange={e=>change(key,{addendum:e.target.value})}/>
          <select aria-label={name+" provider class"} value={m.preference??""} onChange={e=>change(key,{preference:e.target.value||null})}>
            <option value="">Default provider class</option>
            {["coding","reviewing","reasoning","vision","mock"].map(p=><option key={p}>{p}</option>)}
          </select>
        </details>}
      </div>;
    })}</div>
    <button onClick={()=>void submit("edit",{part:"team",version:team.version,upsert:members,
      remove:team.body.items.filter(m=>!members.some(i=>i.key===m.key)).map(m=>m.key)})}>Save team revision</button>
    <button onClick={()=>set(team.body.items)}>Discard team edits</button>
    <small>Approval applies to the saved version only. Save changes first.</small>
  </Panel>;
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
  if(!view) return <p>{query.isError?"Project review unavailable":"Loading project…"}</p>;
  const {requirements:req,roadmap:map,team,configuration}=view.parts;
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
    {req && <Panel key={"r"+req.version} name="requirements" part={req} submit={submit}>
      {Array.from(new Set(req.body.items.map(i=>i.category))).map(category=><div key={category}><h4>{category}</h4>
        {req.body.items.filter(i=>i.category===category).map(i=><div className="record" key={i.key}>
          <strong>{i.key} · {i.summary}</strong><small>{i.owner} · {i.status} {view.stale.includes(i.key)?"· Stale":""}</small>
          <small>{i.citation}</small>
          {i.status!=="confirmed" && <button onClick={()=>void submit("edit",{part:"requirements",version:req.version,
            upsert:[{...i,status:"confirmed"}]})}>Confirm {i.key}</button>}
        </div>)}</div>)}
    </Panel>}
    {team && <TeamEditor key={"t"+team.version} view={view} submit={submit}/>}
    {map && <Panel key={"m"+map.version} name="roadmap" part={map} submit={submit}>
      {!!view.uncovered.length && <p className="notice">Missing roadmap links · {view.uncovered.join(", ")}</p>}
      {map.body.items.map(i=><div className="record" key={i.key}>
        <strong>{i.kind} · {i.key} · {i.title}</strong> {view.affected.includes(i.key) && <span className="notice">Affected</span>}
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
    {configuration && <section><h3>Configuration · {configuration.state}</h3>
      <p>Review requirements, team and roadmap above. Each saved part needs approval first.</p>
      <Decisions target="configuration" part={configuration} submit={submit}
        disabled={[req,team,map].some(p=>p?.state!=="approved")}/>
    </section>}
    <ConfigPanel projectId={project.id} view={view} refresh={()=>query.refetch()}/>
  </fieldset>;
}
