import { useEffect, useState, type CSSProperties } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import Workbench from "../Workbench";
import { BoardPanel } from "./BoardPanel";
import { SessionList, type SessionRow } from "./SessionList";
import { ReferenceProvider } from "./reference";
import { ResizeHandle } from "./ResizeHandle";
import "./shell.css";

const PREFIX = "#/session/";
const HIDDEN = "vf.sessions.hidden";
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
function useNarrow() {
  const [narrow, setNarrow] = useState(() => window.innerWidth < 760);
  useEffect(() => {
    const sync = () => setNarrow(window.innerWidth < 760);
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);
  return narrow;
}

const CHAT_WIDTH = "vf.chatWidth";
const CHAT_MIN = 320;
// The dock (sessions list when shown, plus gaps) takes 296 px, or 24 px without the list; the chat gets the rest of 70%.
const chatMax = (vw: number, listHidden: boolean) => Math.max(CHAT_MIN, Math.min(900, vw * 0.7 - (listHidden ? 24 : 296)));
const chatDefault = (vw: number) => Math.min(440, vw * 0.45); // the stylesheet default, min(440px, 45vw)
function useChatWidth(listHidden: boolean) {
  const [stored, setStored] = useState<number | null>(() => {
    const n = Number(localStorage.getItem(CHAT_WIDTH));
    return Number.isFinite(n) && n > 0 ? n : null;
  });
  const [vw, setVw] = useState(() => window.innerWidth);
  useEffect(() => {
    const sync = () => setVw(window.innerWidth);
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);
  const min = CHAT_MIN, max = chatMax(vw, listHidden);
  const width = Math.min(max, Math.max(min, stored ?? chatDefault(vw)));
  /** Live while dragging; the width is written to localStorage only when final (release, key press, reset). */
  function set(next: number | null, final = true) {
    if (final) {
      if (next === null) localStorage.removeItem(CHAT_WIDTH); else localStorage.setItem(CHAT_WIDTH, String(Math.round(next)));
    }
    setStored(next === null ? null : Math.round(next));
  }
  return { width, min, max, custom: stored !== null, set };
}

// The board is the bottom layer and fills the screen; the sessions and chat panels float docked on the left over it.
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
  const narrow = useNarrow();
  const [hidden, setHidden] = useState(() => {
    const saved = localStorage.getItem(HIDDEN);
    return saved === null ? window.innerWidth < 1100 : saved === "1";
  });
  const chat = useChatWidth(hidden);
  const [boardView, setBoardView] = useState(false);
  function hide(value: boolean) {
    localStorage.setItem(HIDDEN, value ? "1" : "0");
    setHidden(value);
  }
  function choose(next: string | null) {
    setSessionId(next);
    if (narrow) hide(true);
    void client.invalidateQueries({ queryKey: key });
  }
  const [boardTick, setBoardTick] = useState(0); // bumped when the chat records something the board shows
  const showBoard = !narrow || boardView;
  // The board keeps refreshing while the open session has not ended.
  const row = sessions.data?.find(r => r.id === sessionId);
  const live = !!row && (row.state === "starting" || row.state === "active"); // the backend's LIVE_STATES
  return <ReferenceProvider><div className={"sh-screen" + (hidden ? "" : " has-list") + (narrow ? " narrow" : "")}
    style={chat.custom && !narrow ? { "--dock": chat.width + (hidden ? 24 : 296) + "px" } as CSSProperties : undefined}>
    {showBoard && <BoardPanel projectId={projectId} sessionId={sessionId} live={live} refresh={boardTick} />}
    <div className="sh-dock">
      {!hidden && <aside className="sh-list" aria-label="Sessions">
        <header>
          <h2>Sessions</h2>
          <button className="icon-button" aria-label="Hide sessions" title="Hide sessions" onClick={() => hide(true)}><PanelLeftClose /></button>
        </header>
        <SessionList rows={sessions.data} selected={sessionId} loading={sessions.isPending} error={sessions.isError}
          onSelect={choose} onNew={() => choose(null)} />
      </aside>}
      {hidden && <button className="sh-show" aria-label="Show sessions" title="Show sessions" onClick={() => hide(false)}><PanelLeftOpen /></button>}
      <section className="sh-chat" aria-label="Session" hidden={narrow && boardView}
        style={chat.custom && !narrow ? { width: chat.width } : undefined}>
        <Workbench key={projectId} embedded projectId={projectId} sessionId={sessionId} onSessionChange={choose} onBoardChange={() => setBoardTick(n => n + 1)} />
      </section>
      {!narrow && <ResizeHandle value={chat.width} min={chat.min} max={chat.max}
        onChange={chat.set} onReset={() => chat.set(null)} />}
    </div>
    {narrow && <button className="sh-view" onClick={() => setBoardView(v => !v)}>{boardView ? "Chat" : "Board"}</button>}
  </div></ReferenceProvider>;
}
