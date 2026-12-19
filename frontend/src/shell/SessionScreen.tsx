import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PanelLeft } from "lucide-react";
import Workbench from "../Workbench";
import { BoardPanel } from "./BoardPanel";
import { SessionList, type SessionRow } from "./SessionList";
import "./shell.css";

const PREFIX = "#/session/";
export function hashSession() {
  return window.location.hash.startsWith(PREFIX) ? decodeURIComponent(window.location.hash.slice(PREFIX.length)) : "";
}
function useSessionHash(): [string, (id: string | null) => void] {
  const [id, setId] = useState(hashSession);
  useEffect(() => {
    const sync = () => setId(hashSession());
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);
  function change(next: string | null) {
    const hash = next ? PREFIX + encodeURIComponent(next) : "";
    if (window.location.hash !== hash) history.pushState(null, "", window.location.pathname + window.location.search + hash);
    setId(next ?? "");
  }
  return [id, change];
}

export function SessionScreen({ projectId }: { projectId: string }) {
  const [sessionId, setSessionId] = useSessionHash();
  const client = useQueryClient();
  const key = ["shell-sessions", projectId];
  const sessions = useQuery({
    queryKey: key,
    queryFn: async (): Promise<SessionRow[]> => {
      const r = await fetch("/api/projects/" + encodeURIComponent(projectId) + "/sessions",
        { headers: { "X-Void-Foundry": "local" } });
      if (!r.ok) throw Error();
      return ((await r.json()) as { sessions?: SessionRow[] }).sessions ?? [];
    },
    retry: false, refetchInterval: 5000, refetchOnWindowFocus: false,
  });
  const [collapsed, setCollapsed] = useState(() => window.innerWidth < 900);
  const [drawer, setDrawer] = useState(false);
  const [width, setWidth] = useState(40);
  const grid = useRef<HTMLDivElement>(null);
  function drag(e: React.PointerEvent) {
    e.preventDefault();
    const box = grid.current?.getBoundingClientRect();
    if (!box?.width) return;
    const move = (m: PointerEvent) => setWidth(Math.min(70, Math.max(20, ((box.right - m.clientX) / box.width) * 100)));
    const stop = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", stop); };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }
  function choose(next: string | null) {
    setSessionId(next);
    setDrawer(false);
    void client.invalidateQueries({ queryKey: key });
  }
  return <div ref={grid} className={"sh-screen" + (collapsed ? " board-collapsed" : "") + (drawer ? " drawer-open" : "")}
    style={{ "--board-width": width + "%" } as React.CSSProperties}>
    <aside className="sh-list" aria-label="Sessions">
      <SessionList rows={sessions.data} selected={sessionId} loading={sessions.isPending} error={sessions.isError}
        onSelect={choose} onNew={() => choose(null)} />
    </aside>
    <section className="sh-chat" aria-label="Session">
      <button className="sh-drawer-toggle" aria-expanded={drawer} onClick={() => setDrawer(v => !v)}><PanelLeft /> Sessions</button>
      <Workbench key={projectId} embedded projectId={projectId} sessionId={sessionId} onSessionChange={choose} />
    </section>
    {!collapsed && <div className="sh-split" role="separator" aria-orientation="vertical" aria-label="Resize board" tabIndex={0}
      aria-valuenow={Math.round(width)} aria-valuemin={20} aria-valuemax={70} onPointerDown={drag}
      onKeyDown={e => {
        if (e.key === "ArrowLeft") setWidth(v => Math.min(70, v + 5));
        if (e.key === "ArrowRight") setWidth(v => Math.max(20, v - 5));
      }} />}
    <BoardPanel collapsed={collapsed} onToggle={() => setCollapsed(v => !v)} />
  </div>;
}
