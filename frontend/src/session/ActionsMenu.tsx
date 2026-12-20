import { useEffect, useRef, useState, type ReactNode } from "react";

/** The "⋯" button and its menu. Items are `<button role="menuitem">`; picking one closes the menu. Escape closes it without reaching the interrupt shortcut. */
export function ActionsMenu({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } };
    document.addEventListener("mousedown", away);
    window.addEventListener("keydown", key, true);
    return () => { document.removeEventListener("mousedown", away); window.removeEventListener("keydown", key, true); };
  }, [open]);
  return <div className="ss-menu" ref={root}>
    <button type="button" className="ss-menu-button" aria-label="Session actions" aria-haspopup="menu" aria-expanded={open}
      onClick={() => setOpen(value => !value)}>⋯</button>
    {open && <div className="ss-menu-list" role="menu"
      onClick={e => { if ((e.target as HTMLElement).closest('button[role="menuitem"]')) setOpen(false); }}>{children}</div>}
  </div>;
}

export function DismissButton({ label, onClick }: { label: string; onClick: () => void }) {
  return <button type="button" className="ss-dismiss" aria-label={label} onClick={onClick}>
    <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true"><path d="M1 1l8 8M9 1l-8 8" stroke="currentColor" strokeWidth="1.5" fill="none" /></svg>
  </button>;
}
