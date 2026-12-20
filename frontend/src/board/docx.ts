// .docx cards: Word to HTML in the browser (mammoth, bundled with the app; nothing is fetched), then rebuilt from an allow-list
// so nothing active can survive: no scripts, event handlers, styles, links or images. Embedded pictures are dropped.

const TAGS = new Set(["p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
  "strong", "b", "em", "i", "u", "s", "sub", "sup", "br", "blockquote", "code", "pre", "hr", "caption"]);
const DROP_WITH_CONTENT = new Set(["script", "style", "iframe", "object", "embed", "template", "noscript", "svg", "math", "title", "head", "meta", "link", "base"]);
const NUMBER_ATTRS: Record<string, string[]> = { td: ["colspan", "rowspan"], th: ["colspan", "rowspan"] };

/** HTML from a converter, rebuilt with only allow-listed elements and a few numeric attributes. Parsed in an inert document. */
export function sanitizeDocHtml(html: string): string {
  const source = new DOMParser().parseFromString(html, "text/html");
  const target = document.implementation.createHTMLDocument("");
  const copy = (from: Node, into: Node) => {
    for (const node of Array.from(from.childNodes)) {
      if (node.nodeType === Node.TEXT_NODE) { into.appendChild(target.createTextNode(node.textContent ?? "")); continue; }
      if (node.nodeType !== Node.ELEMENT_NODE) continue;
      const el = node as Element;
      const name = el.localName.toLowerCase();
      if (DROP_WITH_CONTENT.has(name)) continue;
      if (!TAGS.has(name)) { copy(el, into); continue; } // an unknown element (a, img, span, div...) keeps its text only
      const clean = target.createElement(name);
      for (const attr of NUMBER_ATTRS[name] ?? []) {
        const value = el.getAttribute(attr);
        if (value && /^\d{1,3}$/.test(value)) clean.setAttribute(attr, value);
      }
      into.appendChild(clean);
      copy(el, clean);
    }
  };
  const out = target.createElement("div");
  copy(source.body, out);
  return out.innerHTML;
}

/** The formatted HTML of a .docx (headings, lists, tables, bold and italic), sanitised. Rejects when the file cannot be read. */
export async function docxToHtml(bytes: ArrayBuffer): Promise<string> {
  const loaded = await import("mammoth/mammoth.browser.min.js");
  const mammoth = loaded.default ?? loaded; // the UMD bundle arrives as the namespace or as its default, depending on the bundler
  const result = await mammoth.convertToHtml({ arrayBuffer: bytes }, {
    convertImage: mammoth.images.imgElement(() => Promise.resolve({ src: "" })),
  });
  return sanitizeDocHtml(result.value);
}
