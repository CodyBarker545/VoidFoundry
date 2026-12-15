import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import Projects from "../src/Projects";

afterEach(()=>{cleanup();vi.unstubAllGlobals();});

function mount(providers:string[]) {
  const calls:{path:string;data:Record<string,unknown>}[]=[];
  const team={version:2,fingerprint:"abc",state:"pending",history:[],
    body:{items:[{key:"orchestrator"}]}};
  const view={sources:[],providers,inventory:{},jobs:[],sections:[],parts:{team},roles:{
    orchestrator:"Director",qa_engineer:"Quality engineer"},suggestion:["orchestrator"],
    affected_roles:[],questions:[]};
  vi.stubGlobal("fetch",async(path:string,options:RequestInit)=>{
    expect(options.headers).toMatchObject({"X-Void-Foundry":"local"});
    if(options.body) calls.push({path,data:JSON.parse(String(options.body))});
    return {ok:true,json:async()=>view};
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <Projects project={{id:"sample",name:"Synthetic"}} select={()=>{}}/>
  </QueryClientProvider>);
  return calls;
}

test("analysis is explicit and uses the selected project and provider", async()=>{
  const calls=mount(["mock"]);
  const button=await screen.findByText("Analyze changes");
  expect(calls).toHaveLength(0);
  fireEvent.click(button);
  await waitFor(()=>expect(calls).toEqual([{path:"/api/projects/sample/jobs",data:{kind:"analyze",provider:"mock"}}]));
});

test("local team selection does not enable providers or approve the revision", async()=>{
  const calls=mount([]);
  expect((await screen.findByText("Analyze changes")).hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByLabelText("Quality engineer"));
  fireEvent.change(screen.getByLabelText("Quality engineer addendum"),{target:{value:"Check focus order"}});
  fireEvent.click(screen.getByText("Save team revision"));
  await waitFor(()=>expect(calls).toEqual([{path:"/api/projects/sample/edit",data:{part:"team",
    version:2,remove:[],upsert:[{key:"orchestrator"},{key:"qa_engineer",addendum:"Check focus order"}]}}]));
});
