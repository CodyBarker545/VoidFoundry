// Excalidraw loads its fonts from this path; the Vite config serves them locally so nothing comes from a CDN.
declare global { interface Window { EXCALIDRAW_ASSET_PATH?: string } }
export const ASSET_PATH = "/board-assets/";
window.EXCALIDRAW_ASSET_PATH = ASSET_PATH;
