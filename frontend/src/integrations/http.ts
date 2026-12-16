/** Shared JSON calls with the local header on every request. */
export class HttpError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message); }
}

/** Reads {detail: {code, detail}} (FastAPI nested) or a flat {code, detail} body. */
export function conflictCode(body: unknown): string {
  const obj = (body && typeof body === "object" ? body : {}) as { code?: unknown; detail?: unknown };
  if (typeof obj.code === "string") return obj.code;
  const nested = obj.detail && typeof obj.detail === "object" ? obj.detail as { code?: unknown } : {};
  return typeof nested.code === "string" ? nested.code : "";
}

export async function jsonCall<T>(url: string, messages: Record<string, string>, method = "GET", data?: unknown,
  signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { method, cache: "no-store", signal,
    headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data) });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const code = conflictCode(body);
    const detail: unknown = body?.detail;
    const message = detail && typeof detail === "object" ? (detail as { detail?: unknown }).detail : detail;
    const plain = typeof message === "string" ? message.trim() : "";
    throw new HttpError(response.status, code, messages[code]
      ?? (response.status === 404 ? "Not found." : plain || `Request failed (${response.status}).`));
  }
  return body as T;
}
