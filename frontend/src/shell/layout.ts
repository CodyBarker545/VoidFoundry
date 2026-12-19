// Pure width logic for the session screen: the chat keeps its minimum and is never the narrower column by default.
export const LIST = 260, NARROW_LIST = 220, GAPS = 36, SPLIT = 6, MIN_MIDDLE = 480, MIN_BOARD = 240, RAIL = 44;

export type BoardLayout = { collapsed: boolean; width: number; list: number };

/** `total` is the shell's own width in px (0 or less means not measured yet). `wanted` is the user's dragged width, if any. */
export function boardLayout(total: number, wanted?: number): BoardLayout {
  // Too narrow for the list, the 480 chat and the collapsed strip: narrow the list; the chat takes what remains.
  const list = total - LIST - 2 * (GAPS / 3) - RAIL < MIN_MIDDLE ? NARROW_LIST : LIST;
  const space = total - list - GAPS - SPLIT;
  const room = space - MIN_MIDDLE;
  if (room < MIN_BOARD) return { collapsed: true, width: Math.max(MIN_BOARD, room), list };
  const width = wanted === undefined ? Math.min(Math.round(space * 0.4), room) : Math.min(Math.max(wanted, MIN_BOARD), room);
  return { collapsed: false, width: Math.max(width, MIN_BOARD), list };
}
