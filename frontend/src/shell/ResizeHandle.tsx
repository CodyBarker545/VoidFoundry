import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

const STEP = 16;
type Props = { value: number; min: number; max: number; onChange: (next: number, final: boolean) => void; onReset: () => void };

// A vertical separator on the chat panel's board-facing edge: drag, arrow keys, Home/End, Enter or double-click to reset.
export function ResizeHandle({ value, min, max, onChange, onReset }: Props) {
  const drag = useRef<{ x: number; width: number; last: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const clamp = (n: number) => Math.min(max, Math.max(min, n));
  function down(e: PointerEvent<HTMLDivElement>) {
    if (e.button > 0) return;
    drag.current = { x: e.clientX, width: value, last: value };
    setDragging(true);
    e.currentTarget.setPointerCapture?.(e.pointerId);
    e.preventDefault();
  }
  function move(e: PointerEvent<HTMLDivElement>) {
    if (!drag.current) return;
    drag.current.last = clamp(drag.current.width + e.clientX - drag.current.x);
    onChange(drag.current.last, false);
  }
  function up(e: PointerEvent<HTMLDivElement>) {
    if (!drag.current) return;
    onChange(drag.current.last, true); // saved once, on release
    drag.current = null;
    setDragging(false);
    if (e.currentTarget.hasPointerCapture?.(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
  }
  function key(e: KeyboardEvent<HTMLDivElement>) {
    const next = e.key === "ArrowLeft" ? value - STEP : e.key === "ArrowRight" ? value + STEP
      : e.key === "Home" ? min : e.key === "End" ? max : null;
    if (e.key === "Enter") { e.preventDefault(); onReset(); }
    else if (next !== null) { e.preventDefault(); onChange(clamp(next), true); }
  }
  return <div className={"sh-resize" + (dragging ? " dragging" : "")} role="separator" aria-orientation="vertical"
    aria-label="Resize chat" aria-valuenow={Math.round(value)} aria-valuemin={min} aria-valuemax={max} tabIndex={0}
    onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onKeyDown={key} onDoubleClick={onReset} />;
}
