import { PanelRightClose, PanelRightOpen } from "lucide-react";

// Placeholder: T-DIR-3 fills this panel with the session's board.
export function BoardPanel({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  return <section className="sh-board" aria-label="Board">
    <header>
      {!collapsed && <h2>Board</h2>}
      <button className="icon-button" aria-expanded={!collapsed} aria-label={collapsed ? "Expand board" : "Collapse board"}
        title={collapsed ? "Expand board" : "Collapse board"} onClick={onToggle}>
        {collapsed ? <PanelRightOpen /> : <PanelRightClose />}
      </button>
    </header>
    {!collapsed && <p className="muted">Items this session produces will appear here.</p>}
  </section>;
}
