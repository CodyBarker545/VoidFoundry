// Milestone E first slice: .glb run outputs on a Changes card, read from the kept branch and
// previewed inline. Read-only: no generation, approval or placement here. The 3D viewer sits
// behind the small `Viewer` interface so tests can replace it (jsdom has no WebGL).
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

export type AssetItem = { path: string; size: number; sha256: string | null; valid: boolean; too_large: boolean; reason: string | null };
type AssetList = { read_only: boolean; branch_available: boolean; assets: AssetItem[]; max_bytes: number };

export interface Viewer { load(url: string): Promise<void>; reset(): void; dispose(): void }
export type ViewerFactory = (host: HTMLElement) => Promise<Viewer>;

export class WebGLUnavailable extends Error {}
export class UnsupportedModel extends Error {}

const HEADERS = { "X-Void-Foundry": "local" };
const COMPRESSED = "Compressed meshes are not supported yet.";

function formatSize(bytes: number) {
  return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MiB` : bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KiB` : `${bytes} B`;
}

export function assetUrl(base: string, path: string) {
  return `${base}/${path.split("/").map(encodeURIComponent).join("/")}`;
}

export function problemText(error: unknown) {
  if (error instanceof WebGLUnavailable) return "3D preview needs WebGL, which is not available in this browser.";
  if (error instanceof UnsupportedModel) return error.message;
  return "This model could not be loaded for preview.";
}

/** The real viewer: three.js with a GLTFLoader and orbit controls. Loaded on first preview. */
export const createThreeViewer: ViewerFactory = async host => {
  // three ships no type declarations and no other package is allowed here, so these are untyped.
  // @ts-expect-error untyped module
  const THREE = await import("three");
  // @ts-expect-error untyped module
  const { GLTFLoader } = await import("three/addons/loaders/GLTFLoader.js");
  // @ts-expect-error untyped module
  const { OrbitControls } = await import("three/addons/controls/OrbitControls.js");
  let renderer: any;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true });
  } catch {
    throw new WebGLUnavailable();
  }
  const width = host.clientWidth || 480, height = host.clientHeight || 320;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(width, height);
  host.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  scene.add(new THREE.HemisphereLight(0xffffff, 0x444455, 2.2));
  const light = new THREE.DirectionalLight(0xffffff, 2);
  light.position.set(3, 5, 4);
  scene.add(light);
  const camera = new THREE.PerspectiveCamera(45, width / height, 0.01, 1000);
  camera.position.set(0, 0, 3);
  const controls = new OrbitControls(camera, renderer.domElement);
  const aborter = new AbortController();
  let frame = 0, disposed = false, model: any = null, home = { distance: 3 };

  const render = () => {
    if (disposed) return;
    controls.update();
    renderer.render(scene, camera);
    frame = requestAnimationFrame(render);
  };
  const fit = () => {
    const box = new THREE.Box3().setFromObject(model);
    const size = box.getSize(new THREE.Vector3()).length() || 1;
    const center = box.getCenter(new THREE.Vector3());
    home = { distance: size * 1.2 };
    camera.near = size / 100;
    camera.far = size * 100;
    camera.updateProjectionMatrix();
    controls.target.copy(center);
    reset();
  };
  const reset = () => {
    const target = controls.target;
    camera.position.set(target.x + home.distance * 0.6, target.y + home.distance * 0.5, target.z + home.distance);
    controls.update();
  };
  const disposeObject = (root: any) => root?.traverse?.((node: any) => {
    node.geometry?.dispose();
    for (const material of [].concat(node.material ?? [])) {
      for (const value of Object.values(material as Record<string, any>)) if (value?.isTexture) value.dispose();
      (material as any).dispose();
    }
  });
  const disposeModel = () => {
    if (!model) return;
    disposeObject(model);
    scene.remove(model);
    model = null;
  };

  return {
    async load(url) {
      const response = await fetch(url, { headers: HEADERS, cache: "no-store", signal: aborter.signal });
      if (!response.ok) throw new Error(`asset request failed (${response.status})`);
      const data = await response.arrayBuffer();
      if (disposed) return;
      // Its own manager, so the global default manager is untouched. Only embedded (blob or data)
      // resources load; a GLB must not make the page fetch anything else.
      const manager = new THREE.LoadingManager();
      const loader = new GLTFLoader(manager);
      manager.setURLModifier((u: string) => (u.startsWith("blob:") || u.startsWith("data:") ? u : "data:,"));
      const gltf = await new Promise<any>((resolve, reject) => loader.parse(data, "", resolve, reject)).catch(error => {
        if (/DRACO|meshopt|KTX2|basis/i.test(String(error?.message ?? error))) throw new UnsupportedModel(COMPRESSED);
        throw error;
      });
      if (disposed) { disposeObject(gltf.scene); return; }
      disposeModel();
      model = gltf.scene;
      scene.add(model);
      fit();
      cancelAnimationFrame(frame);
      render();
    },
    reset() { if (model) reset(); },
    dispose() {
      if (disposed) return;
      disposed = true;
      aborter.abort();
      cancelAnimationFrame(frame);
      disposeModel();
      controls.dispose();
      renderer.dispose();
      renderer.forceContextLoss?.();
      renderer.domElement.remove();
    },
  };
};

function PreviewPane({ asset, url, makeViewer, onClose }: {
  asset: AssetItem; url: string; makeViewer: ViewerFactory; onClose: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<Viewer | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "problem">("loading");
  const [problem, setProblem] = useState("");
  useEffect(() => {
    let cancelled = false;
    makeViewer(host.current as HTMLElement).then(async created => {
      if (cancelled) { created.dispose(); return; }
      viewer.current = created;
      try {
        await created.load(url);
        if (!cancelled) setState("ready");
      } catch (error) {
        if (!cancelled) { setProblem(problemText(error)); setState("problem"); }
      }
    }, error => { if (!cancelled) { setProblem(problemText(error)); setState("problem"); } });
    return () => { cancelled = true; viewer.current?.dispose(); viewer.current = null; };
  }, [makeViewer, url]);
  return <div className="asset-preview" aria-label={`Preview of ${asset.path}`}>
    <div className="exec-bar">
      <b>{asset.path}</b>
      <button type="button" className="ghost" disabled={state !== "ready"} onClick={() => viewer.current?.reset()}>Reset view</button>
      <button type="button" className="ghost" onClick={onClose}>Close preview</button>
    </div>
    {state === "loading" && <p role="status">Loading model…</p>}
    {state === "problem" && <p role="alert">{problem}</p>}
    <div ref={host} className="asset-viewer" style={{ width: "100%", height: 320, display: state === "problem" ? "none" : "block" }} />
    <small>Drag to orbit, scroll to zoom.</small>
  </div>;
}

export function ChangeAssets({ projectId, changeId, findings = [], createViewer = createThreeViewer }: {
  projectId: string; changeId: string; findings?: { rule: string; path?: string | null }[]; createViewer?: ViewerFactory;
}) {
  const base = `/api/projects/${projectId}/changes/${changeId}/assets`;
  const [open, setOpen] = useState<string | null>(null);
  const list = useQuery({ queryKey: [base], retry: false, queryFn: async () => {
    const response = await fetch(base, { headers: HEADERS, cache: "no-store" });
    if (!response.ok) throw new Error("assets unavailable");
    return response.json() as Promise<AssetList>;
  } });
  if (!list.data?.assets.length) return null;
  const flagged = new Set(findings.filter(f => f.rule.startsWith("GP-ASSET-1")).map(f => f.path));
  const current = list.data.assets.find(a => a.path === open && a.valid);
  return <div className="change-assets">
    <b>Assets</b> <small>(.glb files this change adds or modifies, read from the kept branch)</small>
    <ul className="files">{list.data.assets.map(a => <li key={a.path}>
      <code>{a.path}</code> <small>{formatSize(a.size)}{a.sha256 && <> · sha256 <code>{a.sha256.slice(0, 12)}</code></>}</small>{" "}
      {a.valid ? <><span className="tag">valid</span>{" "}{flagged.has(a.path) && <span className="tag" role="note">3D asset: review before merging (finding GP-ASSET-1)</span>}</>
        : <span className="tag" role="note">invalid: {a.reason ?? "unknown"}</span>}{" "}
      {a.valid && <button type="button" className="ghost" aria-label={`Preview ${a.path}`}
        onClick={() => setOpen(open === a.path ? null : a.path)}>Preview</button>}
    </li>)}</ul>
    {current && <PreviewPane key={current.path} asset={current} url={assetUrl(base, current.path)} makeViewer={createViewer}
      onClose={() => setOpen(null)} />}
  </div>;
}
