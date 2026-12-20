import { useEffect, useRef, useState } from "react";

export type Attachment = { id: string; name: string; media_type: string; width: number; height: number; bytes: number };

export const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
export const MAX_ATTACHMENTS = 4;
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;

const MESSAGES: Record<string, string> = {
  malformed: "The file could not be read as an image.",
  state: "This session is not active, so images cannot be attached.",
  busy: "The agent is busy. Attach images when the current turn has finished.",
  images_unsupported: "This session's provider does not accept images.",
  unsupported_image: "That file is not a PNG, JPEG, WebP or GIF image the server can read.",
  media_type_mismatch: "The file's contents do not match its image type.",
  attachment_unknown: "An attached image is no longer available. Attach it again.",
};

/** Message for a refusal code; 413 means a single upload on upload and the combined size on send. */
export function attachmentMessage(code: string | undefined, sending: boolean): string | undefined {
  if (code === "too_large") return sending
    ? "The attached images are too large to send together (at most 4 images and 512 KiB in total)."
    : "That image is too large. Images can be up to 5 MiB, 8000 pixels on a side and 16,777,216 pixels in total (for example 4096 × 4096). Resize it and try again.";
  return code ? MESSAGES[code] : undefined;
}

function encode(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(new Error("The image could not be read."));
    reader.readAsDataURL(file);
  });
}

/** Uploads one image; throws an Error carrying the refusal `code` when the server refuses it. */
export async function uploadImage(url: string, file: File): Promise<Attachment> {
  if (!IMAGE_TYPES.includes(file.type)) throw Object.assign(new Error(MESSAGES.unsupported_image), { code: "unsupported_image" });
  if (file.size > MAX_UPLOAD_BYTES) throw Object.assign(new Error(attachmentMessage("too_large", false)), { code: "too_large" });
  const name = file.name.slice(0, 120);
  const response = await fetch(url + "/attachments", {
    cache: "no-store", method: "POST",
    headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: JSON.stringify({ media_type: file.type, data: await encode(file), ...(name ? { name } : {}) }),
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    const code = typeof detail?.code === "string" ? detail.code : undefined;
    throw Object.assign(new Error(attachmentMessage(code, false) ??
      (response.status === 403 ? "The upload was refused." : response.status === 404 ? "That session no longer exists." : "The image could not be uploaded.")), { code });
  }
  return { id: body.attachment_id, name, media_type: body.media_type, width: body.width, height: body.height, bytes: body.bytes };
}

/** The thumbnail route needs the guard header, which an <img src> cannot send: fetch it and show a blob URL. */
export function Thumbnail({ src, alt }: { src: string; alt: string }) {
  const [shown, setShown] = useState<string>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let blobUrl: string | undefined;
    let stale = false;
    setShown(undefined);
    setFailed(false);
    fetch(src, { cache: "no-store", headers: { "X-Void-Foundry": "local" } }).then(async response => {
      if (!response.ok) throw new Error("thumbnail");
      const url = URL.createObjectURL(await response.blob());
      if (stale) URL.revokeObjectURL(url);
      else { blobUrl = url; setShown(url); }
    }).catch(() => { if (!stale) setFailed(true); });
    return () => { stale = true; if (blobUrl) URL.revokeObjectURL(blobUrl); };
  }, [src]);
  if (shown) return <img className="wb-thumb" src={shown} alt={alt} width={64} height={64} />;
  return <span className="wb-thumb wb-thumb-empty" role={failed ? "img" : undefined} aria-label={failed ? alt + " (preview unavailable)" : undefined}
    >{failed ? "No preview" : "Loading…"}</span>;
}

export function imageFiles(list: FileList | File[] | null | undefined): File[] {
  return Array.from(list ?? []).filter(file => file.type.startsWith("image/") || file.type === "");
}

const PAPERCLIP = "M13.5 7.5l-5.6 5.6a3 3 0 01-4.2-4.2l6-6a2 2 0 012.9 2.8l-6 6a1 1 0 01-1.4-1.4l5.3-5.3";
/** The attach icon button, the hidden file input and the thumbnails. The form lays the button beside the message box. */
export function AttachmentTray({ url, items, uploading, disabled, provider, onPick, onRemove }: {
  url: string; items: Attachment[]; uploading: number; disabled: boolean; provider: string;
  onPick: (files: File[]) => void; onRemove: (id: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <button type="button" className="wb-attach-btn" aria-label="Attach images" disabled={disabled || items.length + uploading >= MAX_ATTACHMENTS}
      title={"Attached images are sent to " + provider + "'s service with your message. Up to " + MAX_ATTACHMENTS + "; paste or drop works too."}
      onClick={() => input.current?.click()}>
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d={PAPERCLIP} stroke="currentColor" strokeWidth="1.3" fill="none" strokeLinecap="round" /></svg>
    </button>
    <input ref={input} type="file" accept={IMAGE_TYPES.join(",")} multiple hidden aria-label="Choose images"
      onChange={e => { onPick(imageFiles(e.target.files)); e.target.value = ""; }} />
    {(items.length > 0 || uploading > 0) && <ul className="wb-thumbs" aria-label="Attached images">
      {items.map(item => <li key={item.id} className="wb-thumb-item">
        <Thumbnail src={url + "/attachments/" + encodeURIComponent(item.id)} alt={item.name || "Attached image"} />
        <button type="button" disabled={disabled} aria-label={"Remove " + (item.name || "image")} onClick={() => onRemove(item.id)}>Remove</button>
      </li>)}
      {uploading > 0 && <li>Uploading {uploading} image{uploading === 1 ? "" : "s"}…</li>}
      <li className="wb-attach-note">Sent to {provider}'s service with your message.</li>
    </ul>}
  </>;
}
