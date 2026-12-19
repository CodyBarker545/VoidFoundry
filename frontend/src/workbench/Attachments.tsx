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
    : "That image is too large to send (at most 5 MiB, 8000 pixels on a side, and it must shrink under 512 KiB).";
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
function Thumbnail({ src, alt }: { src: string; alt: string }) {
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
  if (shown) return <img src={shown} alt={alt} width={64} height={64} style={{ objectFit: "cover", borderRadius: ".3rem" }} />;
  return <span role={failed ? "img" : undefined} aria-label={failed ? alt + " (preview unavailable)" : undefined}
    style={{ display: "inline-block", width: 64, height: 64 }}>{failed ? "No preview" : "Loading…"}</span>;
}

export function imageFiles(list: FileList | File[] | null | undefined): File[] {
  return Array.from(list ?? []).filter(file => file.type.startsWith("image/") || file.type === "");
}

export function AttachmentTray({ url, items, uploading, disabled, provider, onPick, onRemove }: {
  url: string; items: Attachment[]; uploading: number; disabled: boolean; provider: string;
  onPick: (files: File[]) => void; onRemove: (id: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return <div className="wb-attachments" style={{ flexBasis: "100%", display: "grid", gap: ".4rem" }}>
    <div style={{ display: "flex", gap: ".5rem", alignItems: "center", flexWrap: "wrap" }}>
      <button type="button" disabled={disabled || items.length + uploading >= MAX_ATTACHMENTS} onClick={() => input.current?.click()}>Attach images</button>
      <input ref={input} type="file" accept={IMAGE_TYPES.join(",")} multiple hidden aria-label="Choose images"
        onChange={e => { onPick(imageFiles(e.target.files)); e.target.value = ""; }} />
      <small>Attached images are sent to {provider}'s service with your message. Up to {MAX_ATTACHMENTS}; paste or drop works too.</small>
    </div>
    {(items.length > 0 || uploading > 0) && <ul aria-label="Attached images" style={{ display: "flex", gap: ".5rem", listStyle: "none", margin: 0, padding: 0, flexWrap: "wrap" }}>
      {items.map(item => <li key={item.id} style={{ display: "grid", gap: ".2rem", justifyItems: "start" }}>
        <Thumbnail src={url + "/attachments/" + encodeURIComponent(item.id)} alt={item.name || "Attached image"} />
        <button type="button" disabled={disabled} aria-label={"Remove " + (item.name || "image")} onClick={() => onRemove(item.id)}>Remove</button>
      </li>)}
      {uploading > 0 && <li>Uploading {uploading} image{uploading === 1 ? "" : "s"}…</li>}
    </ul>}
  </div>;
}
