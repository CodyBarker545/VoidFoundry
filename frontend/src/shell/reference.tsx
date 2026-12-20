// The link between the board and the chat composer: a card dropped on the composer (or sent from its button)
// puts a reference in the message, and an image card is attached too. The composer registers addReference here.
import { createContext, useContext, useRef, type ReactNode } from "react";

/** What a card drag carries to the chat composer: the item id. */
export const ITEM_DRAG_TYPE = "application/x-foundry-item";

/** The composer's side: insert text at the cursor and attach the image, if any (it keeps the 4-image limit). */
export type AddReference = (text: string, image?: File) => void;
/** What the board knows about a card: its reference text, and how to fetch its picture when it has one. */
export type BoardReference = { text: string; image?: () => Promise<File | null> };
export type ReferenceBridge = {
  addReference: AddReference | null;
  composerSession?: object;
  resolve: ((itemId: string) => BoardReference | null) | null;
};

const Context = createContext<ReferenceBridge | null>(null);

export function ReferenceProvider({ children }: { children: ReactNode }) {
  const bridge = useRef<ReferenceBridge>({ addReference: null, resolve: null });
  return <Context.Provider value={bridge.current}>{children}</Context.Provider>;
}
/** Null outside the session screen (a standalone page has no board). */
export const useReferenceBridge = () => useContext(Context);

/** Hand a board card to the composer. False when no chat is open to receive it. */
export async function deliver(bridge: ReferenceBridge | null, reference: BoardReference | null): Promise<boolean> {
  if (!bridge?.addReference || !reference) return false;
  const session = bridge.composerSession;
  const composer = bridge.addReference;
  let image: File | null = null;
  try { image = (await reference.image?.()) ?? null; } catch { /* the text still goes in */ }
  const stillOpen = session ? bridge.composerSession === session : bridge.addReference === composer;
  if (!stillOpen || !bridge.addReference) return false;
  bridge.addReference(reference.text, image ?? undefined);
  return true;
}

/** `[Board: <title> — <path or "note">, turn N]` (no turn for what the human made). */
export function referenceText(title: string, path: string | undefined, turn: number | null | undefined) {
  const clean = title.replace(/\s+/g, " ").trim();
  return `[Board: ${clean} — ${path || "note"}${turn != null ? `, turn ${turn}` : ""}]`;
}
