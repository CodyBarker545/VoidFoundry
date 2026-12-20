import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { cleanup, configure, createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";

// T-BOARD-FILES: PDF, Word and source-file cards, and the drop refusals for what the board cannot show. Excalidraw is the same
// thin fake as board-drop.test.tsx. jsdom has no PDF viewer: what is checked is that a PDF reaches an iframe as a same-origin
// blob of the right type (and a fake one never does), not how the browser draws it.
const h = vi.hoisted(() => ({
  ready: false, props: null as any, els: [] as any[], force: () => {},
  app: { scrollX: 0, scrollY: 0, zoom: { value: 1 }, width: 1000, height: 600 },
}));
vi.mock("@excalidraw/excalidraw", async () => {
  const React = await import("react");
  const MainMenu: any = ({ children }: any) => <div>{children}</div>;
  MainMenu.DefaultItems = { ChangeCanvasBackground: () => null, Help: () => null };
  const api = () => ({
    getSceneElementsIncludingDeleted: () => h.els,
    getSceneElements: () => h.els.filter((e: any) => !e.isDeleted),
    getAppState: () => h.app,
    updateScene: ({ elements }: any) => { if (elements) { h.els = elements; h.force(); setTimeout(() => h.props.onChange(h.els, h.app), 0); } },
  });
  const Excalidraw = (props: any) => {
    const [, set] = React.useState(0);
    h.props = props; h.force = () => set((n) => n + 1);
    React.useState(() => { h.els = props.initialData.elements; });
    React.useEffect(() => { props.excalidrawAPI(api()); props.onChange(h.els, h.app); h.ready = true; }, []);
    return <div data-testid="canvas">
      {h.els.filter((e: any) => !e.isDeleted && e.link).map((e: any) => <div key={e.id}>{props.renderEmbeddable(e)}</div>)}
      {props.children}
    </div>;
  };
  return {
    Excalidraw, MainMenu, CaptureUpdateAction: { IMMEDIATELY: "i", NEVER: "n" },
    convertToExcalidrawElements: (list: any[]) => list.map((s) => ({ version: 1, isDeleted: false, link: null, ...s })),
    viewportCoordsToSceneCoords: ({ clientX, clientY }: any) => ({ x: clientX, y: clientY }),
  };
});
vi.mock("@git-diff-view/react", () => ({ DiffModeEnum: { Split: 1, Unified: 4 }, DiffView: () => null }));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

import Board from "../src/board/Board";
import { sanitizeDocHtml } from "../src/board/docx";
import { ReferenceProvider } from "../src/shell/reference";

const B = "/api/projects/p/sessions/s/board";
const F = "/api/projects/p/sessions/s/files";
let seq = 0;
const item = (id: string, kind: string, content: Record<string, unknown>, title = id) => ({
  id, kind, title, origin: "human", source: {}, content, x: 10 + 40 * seq, y: 20, width: 300, height: 200, z: seq,
  hidden: false, created_at: "2026-12-19T10:00:" + String(++seq).padStart(2, "0"), updated_at: "",
});
type Call = { method: string; url: string };
let calls: Call[] = [];
let items: any[] = [];
let served: Record<string, Uint8Array | string> = {}; // url path (+ ?path=) -> bytes or text
let uploadStatus = 201;
let uploadDetail: unknown = "no";
let blobs: Blob[] = [];
const res = (status: number, data: unknown = {}, body?: Uint8Array | string) => ({
  ok: status < 300, status, json: async () => data,
  text: async () => (typeof body === "string" ? body : new TextDecoder().decode(body ?? new Uint8Array())),
  arrayBuffer: async () => { const u = typeof body === "string" ? new TextEncoder().encode(body) : body ?? new Uint8Array(); return u.buffer.slice(u.byteOffset, u.byteOffset + u.byteLength); },
  blob: async () => new Blob([(body ?? "") as BlobPart]),
});

beforeAll(() => {
  let n = 0;
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: (b: Blob) => { blobs.push(b); return "blob:fake/" + ++n; }, revokeObjectURL: () => {} }));
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    calls.push({ method, url });
    const [path, query = ""] = url.split("?");
    if (path === B && method === "GET") return res(200, { scene: [], viewport: null, revision: 1, items });
    if (path === B + "/uploads" && method === "POST") return res(uploadStatus, { detail: uploadDetail });
    const key = path === F ? "file:" + new URLSearchParams(query).get("path") : path;
    if (key in served) return res(200, {}, served[key]);
    return res(404);
  });
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { calls = []; items = []; served = {}; blobs = []; uploadStatus = 201; uploadDetail = "no"; });
afterEach(() => cleanup());

const enc = (s: string) => new TextEncoder().encode(s);
const upload = (sha: string, data: Uint8Array | string) => { served[`${B}/uploads/${sha}`] = data; return { upload: sha, name: "x", bytes: 1 }; };

// A stored (uncompressed) zip, written here so the test needs no zip library: enough for a .docx.
function crc32(data: Uint8Array) {
  let c, crc = 0xffffffff;
  for (const byte of data) { c = (crc ^ byte) & 0xff; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; crc = (crc >>> 8) ^ c; }
  return (crc ^ 0xffffffff) >>> 0;
}
function zip(files: Record<string, string>) {
  const parts: Uint8Array[] = [], central: Uint8Array[] = [];
  let offset = 0;
  for (const [name, text] of Object.entries(files)) {
    const nameBytes = enc(name), data = enc(text), crc = crc32(data);
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true); local.setUint16(4, 20, true); local.setUint32(14, crc, true);
    local.setUint32(18, data.length, true); local.setUint32(22, data.length, true); local.setUint16(26, nameBytes.length, true);
    const head = new DataView(new ArrayBuffer(46));
    head.setUint32(0, 0x02014b50, true); head.setUint16(4, 20, true); head.setUint16(6, 20, true); head.setUint32(16, crc, true);
    head.setUint32(20, data.length, true); head.setUint32(24, data.length, true); head.setUint16(28, nameBytes.length, true);
    head.setUint32(42, offset, true);
    parts.push(new Uint8Array(local.buffer), nameBytes, data);
    central.push(new Uint8Array(head.buffer), nameBytes);
    offset += 30 + nameBytes.length + data.length;
  }
  const size = central.reduce((n, p) => n + p.length, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, Object.keys(files).length, true); end.setUint16(10, Object.keys(files).length, true);
  end.setUint32(12, size, true); end.setUint32(16, offset, true);
  const all = [...parts, ...central, new Uint8Array(end.buffer)];
  const out = new Uint8Array(all.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of all) { out.set(p, at); at += p.length; }
  return out;
}
const W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"';
const DOCX = zip({
  "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    + '<Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
  "_rels/.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
  "word/document.xml": `<?xml version="1.0"?><w:document ${W}><w:body>`
    + '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Design Brief</w:t></w:r></w:p>'
    + '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Bold</w:t></w:r><w:r><w:rPr><w:i/></w:rPr><w:t> and italic</w:t></w:r><w:r><w:t>&lt;script&gt;alert(1)&lt;/script&gt;</w:t></w:r></w:p>'
    + '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Cell B</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    + "</w:body></w:document>",
});

async function mount() {
  h.ready = false;
  const view = render(<ReferenceProvider><Board projectId="p" sessionId="s" /></ReferenceProvider>);
  await screen.findByTestId("canvas");
  await waitFor(() => expect(h.ready).toBe(true));
  return view.container.querySelector(".bd-root") as HTMLElement;
}
const dropFile = (root: Element, file: File) => {
  const event = createEvent.drop(root, { dataTransfer: { types: ["Files"], files: [file] } });
  Object.defineProperties(event, { clientX: { value: 5 }, clientY: { value: 5 } });
  fireEvent(root, event);
};
const cardOf = (title: string) => document.querySelector(`.bd-card[data-item-id="${title}"]`) as HTMLElement;

test("a PDF card puts the file in an iframe as a same-origin blob typed application/pdf", async () => {
  items = [item("pdf1", "document", { ...upload("a".repeat(64), enc("%PDF-1.4\n%%EOF")), media_type: "application/pdf", name: "paper.pdf" }, "paper.pdf")];
  await mount();
  const frame = await waitFor(() => { const f = cardOf("pdf1").querySelector("iframe.bd-pdf") as HTMLIFrameElement; expect(f).toBeTruthy(); return f; });
  expect(frame.getAttribute("src")).toMatch(/^blob:/);
  expect(frame.getAttribute("title")).toBe("paper.pdf");
  expect(blobs.map((b) => b.type)).toEqual(["application/pdf"]);
});

test("a file that is called .pdf but is not one is never shown in a viewer (a PDF posted by the agent from the project too)", async () => {
  served["file:docs/fake.pdf"] = enc("<html><script>alert(1)</script></html>");
  served["file:docs/real.pdf"] = enc("%PDF-1.7 ...");
  items = [item("fake", "document", { path: "docs/fake.pdf", revision: "r1" }, "fake.pdf"), item("real", "document", { path: "docs/real.pdf", revision: "r1" }, "real.pdf")];
  await mount();
  await waitFor(() => expect(cardOf("fake").textContent).toContain("This is not a PDF file"));
  expect(cardOf("fake").querySelector("iframe")).toBeNull();
  await waitFor(() => expect(cardOf("real").querySelector("iframe.bd-pdf")).toBeTruthy());
});

test("a .docx card shows headings, bold, italic and tables as sanitised HTML: no scripts, images or links", async () => {
  items = [item("doc1", "document", { ...upload("b".repeat(64), DOCX), media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", name: "brief.docx" }, "brief.docx")];
  await mount();
  const body = await waitFor(() => { const d = cardOf("doc1").querySelector(".bd-docx") as HTMLElement; expect(d).toBeTruthy(); return d; });
  expect(body.querySelector("h1")?.textContent).toBe("Design Brief");
  expect(body.querySelector("strong")?.textContent).toBe("Bold");
  expect(body.querySelector("em")?.textContent).toBe(" and italic");
  expect(Array.from(body.querySelectorAll("td")).map((c) => c.textContent)).toEqual(["Cell A", "Cell B"]);
  expect(body.querySelector("script, img, a, iframe")).toBeNull();
  expect(body.textContent).toContain("<script>alert(1)</script>"); // the text is shown as text, not run
});

test("a Word card whose file cannot be read says so", async () => {
  items = [item("bad", "document", { ...upload("c".repeat(64), enc("not a zip")), media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", name: "bad.docx" }, "bad.docx")];
  await mount();
  await waitFor(() => expect(cardOf("bad").textContent).toContain("This Word file could not be shown"));
});

test("the sanitiser keeps formatting and drops everything active", () => {
  const dirty = '<h2 onclick="x()">Title</h2><p style="x" class="y">a <a href="javascript:alert(1)">link</a> <img src="https://evil.test/p.png" onerror="x()">'
    + '<script>alert(1)</script><iframe src="https://evil.test"></iframe><svg onload="x()"><circle/></svg><object data="x"></object><b>bold</b></p>'
    + '<ul><li>one</li></ul><table><tr><td colspan="2" onclick="x()">c</td><td colspan="javascript:1">d</td></tr></table><style>p{background:url(https://evil.test)}</style><!-- c -->';
  const html = sanitizeDocHtml(dirty);
  expect(html).toBe('<h2>Title</h2><p>a link <b>bold</b></p><ul><li>one</li></ul><table><tbody><tr><td colspan="2">c</td><td>d</td></tr></tbody></table>');
});

test("a source file card shows line numbers and syntax colours, read-only text", async () => {
  items = [item("src1", "code", { ...upload("d".repeat(64), "-- hero\nlocal n = 42\nprint(\"hi\") <b>not markup</b>\n"), media_type: "text/x-source", name: "main.lua" }, "main.lua")];
  await mount();
  const box = await waitFor(() => { const b = cardOf("src1").querySelector(".bd-codebox") as HTMLElement; expect(b).toBeTruthy(); return b; });
  expect(box.querySelector(".bd-gutter")?.textContent).toBe("1\n2\n3\n4");
  expect(box.querySelector(".bd-code .tok-n")?.textContent).toBe("42");
  expect(box.querySelector(".bd-code .tok-s")?.textContent).toBe('"hi"');
  expect(box.querySelector("b")).toBeNull();                       // markup in a source file stays text
  expect(box.textContent).toContain("<b>not markup</b>");
});

test("an old .doc is refused with the plain message, without being uploaded; the server's old_doc answer gives the same one", async () => {
  const root = await mount();
  dropFile(root, new File([new Uint8Array([0xd0, 0xcf, 0x11, 0xe0])], "legacy.doc"));
  expect((await screen.findByRole("alert")).textContent).toBe("legacy.doc: Old .doc files can't be shown; save it as .docx");
  expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  cleanup();
  const again = await mount();
  uploadStatus = 415; uploadDetail = "old_doc";
  dropFile(again, new File(["x"], "renamed.bin"));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("renamed.bin: Old .doc files can't be shown; save it as .docx"));
});

test("other refusals list what the board can show now", async () => {
  const root = await mount();
  uploadStatus = 415;
  dropFile(root, new File(["x"], "tool.exe"));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(
    "tool.exe is not a type the board can show (images, .glb models, PDF and .docx files, .md and .txt files, and common code files)."));
});
