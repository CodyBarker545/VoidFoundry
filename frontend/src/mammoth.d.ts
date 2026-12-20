// The prebuilt browser bundle of mammoth (pinned in package.json) ships no types of its own.
declare module "mammoth/mammoth.browser.min.js" {
  type Image = { read(encoding: string): Promise<string>; contentType: string };
  export function convertToHtml(input: { arrayBuffer: ArrayBuffer },
    options?: { convertImage?: unknown }): Promise<{ value: string; messages: unknown[] }>;
  export const images: { imgElement(convert: (image: Image) => Promise<{ src: string }>): unknown };
  const mammoth: { convertToHtml: typeof convertToHtml; images: typeof images };
  export default mammoth;
}
