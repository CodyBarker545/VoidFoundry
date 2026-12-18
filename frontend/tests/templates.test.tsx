import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import Projects from "../src/Projects";

afterEach(()=>{cleanup();vi.unstubAllGlobals();});

const templates=[
  {name:"python-library",description:"A Python package with pytest tests.",hash:"a".repeat(64),
    sets:{marker:"pyproject.toml",technologies:["python","pytest"],execution:{max_files:15}}},
  {name:"godot-game",description:"A Godot game project.",hash:"b".repeat(64),sets:{marker:"project.godot"}},
];

function mount() {
  const calls:{path:string;data:Record<string,unknown>}[]=[];
  const view={sources:[],providers:[],inventory:{},jobs:[],sections:[],parts:{},roles:{},
    suggestion:[],affected_roles:[],questions:[]};
  vi.stubGlobal("fetch",async(path:string,options:RequestInit)=>{
    if(options.body) calls.push({path,data:JSON.parse(String(options.body))});
    return {ok:true,json:async()=>path==="/api/projects/templates"?templates:view};
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <Projects project={{id:"sample",name:"Synthetic"}} select={()=>{}}/>
  </QueryClientProvider>);
  return calls;
}

async function fill() {
  fireEvent.click(await screen.findByText("Register or create a project"));
  fireEvent.change(screen.getByPlaceholderText("Project name"),{target:{value:"New"}});
  fireEvent.change(screen.getByPlaceholderText("Folder under VF_PROJECTS_PARENT"),{target:{value:"new"}});
  fireEvent.click(screen.getByLabelText(/Confirm .*registration/));
}

test("template select lists templates and previews what each sets", async()=>{
  mount();
  const select=await screen.findByLabelText("Project template");
  await screen.findByRole("option",{name:"python-library"});
  expect(screen.getByRole("option",{name:"None"})).toBeTruthy();
  fireEvent.change(select,{target:{value:"python-library"}});
  const preview=screen.getByLabelText("Template preview");
  expect(preview.textContent).toContain("A Python package with pytest tests.");
  expect(preview.textContent).toContain("technologies: python, pytest");
  expect(preview.textContent).toContain("marker: pyproject.toml");
  expect(preview.textContent).toContain("never grant permissions");
});

test("registration body carries the template and None sends none", async()=>{
  const calls=mount();
  await fill();
  fireEvent.click(screen.getByText("Confirm registration"));
  await waitFor(()=>expect(calls).toHaveLength(1));
  expect(calls[0].data).toEqual({mode:"register",name:"New",folder:"new",marker:"README.md",confirmed:true});
  await screen.findByRole("option",{name:"godot-game"});
  fireEvent.change(screen.getByLabelText("Project template"),{target:{value:"godot-game"}});
  fireEvent.click(screen.getByText("Confirm registration"));
  await waitFor(()=>expect(calls).toHaveLength(2));
  expect(calls[1].path).toBe("/api/projects/register");
  expect(calls[1].data).toEqual({mode:"register",name:"New",folder:"new",template:"godot-game",confirmed:true});
});
