import { lazy, Suspense } from "react";

// The board code (Excalidraw and the viewers) is its own chunk, fetched only when a session is open.
const Board = lazy(() => import("../board/Board"));
const HINT = "Items this session produces will appear here.";

export function BoardPanel({ projectId, sessionId, live = false, refresh = 0 }: { projectId: string; sessionId: string; live?: boolean; refresh?: number }) {
  return <section className="sh-board" aria-label="Board">
    {sessionId
      ? <Suspense fallback={<p className="sh-board-hint muted">Loading board…</p>}>
        <Board key={sessionId} projectId={projectId} sessionId={sessionId} live={live} refresh={refresh} />
      </Suspense>
      : <p className="sh-board-hint muted">{HINT}</p>}
  </section>;
}
