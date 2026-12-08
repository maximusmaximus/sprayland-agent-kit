#!/usr/bin/env node
/**
 * render_pbr_preview.mjs — Photorealistic Three.js WebGL PBR Multi-View Studio Renderer.
 *
 * Uses the EXACT same Three.js GLTFLoader + RoomEnvironment PMREM + ACESFilmic lighting
 * as SPRAY.LAND itself, running inside headless Chrome on your local GPU / Chromium host
 * so reflective chrome, brushed steel, 24k gold, bevelled 3D typography, and AI-generated
 * PBR meshes preview in Telegram exactly as they will appear live on SPRAY.LAND!
 *
 * Usage:
 *   node render_pbr_preview.mjs --glb <path.glb> --out <preview.png> [--title "..."] [--source "..."] [--parcel "..."]
 */

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const STUDIO_DIR = path.dirname(new URL(import.meta.url).pathname).replace(/^\/([A-Za-z]:)/, '$1');
const NODE_MODULES_DIR =
  process.env.SPRAYLAND_NODE_MODULES ||
  path.join(STUDIO_DIR, 'node_modules');
const require = createRequire(import.meta.url);
const { chromium } = require(path.join(NODE_MODULES_DIR, 'playwright-core'));
const THREE_DIR = path.join(NODE_MODULES_DIR, 'three');

function parseArgs(argv) {
  const out = { glb: '', out: '', title: '3D Model Preview', source: 'SPRAY.LAND Studio', parcel: '', scale: '1' };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--glb') out.glb = argv[++i];
    else if (k === '--out') out.out = argv[++i];
    else if (k === '--title') out.title = argv[++i];
    else if (k === '--source') out.source = argv[++i];
    else if (k === '--parcel') out.parcel = argv[++i];
    else if (k === '--scale') out.scale = argv[++i];
  }
  return out;
}

const args = parseArgs(process.argv);
if (!args.glb || !args.out) {
  console.error('Usage: node render_pbr_preview.mjs --glb <file.glb> --out <preview.png>');
  process.exit(2);
}

const glbBytes = fs.readFileSync(args.glb);
const sizeKb = (glbBytes.length / 1024).toFixed(1);

const HTML = `<!doctype html>
<html>
<head>
<meta charset="utf-8"/>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { width: 1200px; height: 760px; overflow: hidden; background: #0a0f18; color: #e8f1ff; font-family: "Segoe UI", system-ui, sans-serif; }
  .header { height: 58px; background: #0f1726; border-bottom: 2px solid #263e5c; display: flex; align-items: center; justify-content: space-between; padding: 0 22px; }
  .title { font-size: 16px; font-weight: 700; color: #00f5d4; letter-spacing: 0.3px; }
  .sub { font-size: 12px; color: #9db6d4; margin-top: 2px; }
  .pill { padding: 6px 14px; border-radius: 8px; background: #3a260c; border: 1px solid #ffd166; color: #ffda7a; font-size: 12px; font-weight: 700; }
  .grid { display: grid; grid-template-columns: 760px 1fr; grid-template-rows: 312px 312px; gap: 14px; padding: 14px 18px; height: 650px; }
  .vp { position: relative; border-radius: 12px; overflow: hidden; background: #101724; border: 2px solid #2b3f5c; }
  .vp-main { grid-row: 1 / span 2; }
  .vp canvas { width: 100%; height: 100%; display: block; }
  .tag { position: absolute; top: 10px; left: 10px; background: rgba(10,15,24,0.82); border: 1px solid #3a5678; border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 600; color: #c7e2ff; letter-spacing: 0.5px; }
  .footer { height: 52px; background: #0f1726; border-top: 2px solid #263e5c; display: flex; align-items: center; justify-content: space-between; padding: 0 22px; font-size: 13px; }
  .meta { color: #d8e8ff; font-weight: 600; }
  .cta { color: #00f5d4; font-weight: 600; }
</style>
<script type="importmap">
{
  "imports": {
    "three": "/three/build/three.module.js",
    "three/addons/": "/three/examples/jsm/"
  }
}
</script>
</head>
<body>
  <div class="header">
    <div>
      <div class="title" id="hdrTitle"></div>
      <div class="sub" id="hdrSub"></div>
    </div>
    <div class="pill">PBR STUDIO PREVIEW · AWAITING APPROVAL</div>
  </div>
  <div class="grid">
    <div class="vp vp-main"><canvas id="cMain"></canvas><div class="tag">3/4 HERO FRONT (+Z) · +Y UP</div></div>
    <div class="vp"><canvas id="cBack"></canvas><div class="tag">REVERSE / BACK (-Z) · +Y UP</div></div>
    <div class="vp"><canvas id="cTop"></canvas><div class="tag">TOP FOOTPRINT (+Y VIEW)</div></div>
  </div>
  <div class="footer">
    <div class="meta" id="ftrMeta">Loading 3D mesh...</div>
    <div class="cta">Tap ✅ Approve & Place or ❌ Reject in Telegram</div>
  </div>
<script type="module">
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const cfg = window.__CFG__;
document.getElementById('hdrTitle').textContent = 'SPRAY.LAND 3D STUDIO  |  ' + cfg.title.slice(0, 56);
document.getElementById('hdrSub').textContent = 'Engine: ' + cfg.source + '  ·  Scale: ' + cfg.scale + 'x' + (cfg.parcel ? '  ·  Land: ' + cfg.parcel : '');

const loader = new GLTFLoader();
const dracoLoader = new DRACOLoader();
dracoLoader.setDecoderPath('/three/examples/jsm/libs/draco/gltf/');
loader.setDRACOLoader(dracoLoader);
loader.setMeshoptDecoder(MeshoptDecoder);

loader.load('/model.glb', (gltf) => {
  const root = gltf.scene;
  const userScale = Math.max(0.01, Number(cfg.scale) || 1);
  if (Math.abs(userScale - 1) > 1e-4) {
    root.scale.multiplyScalar(userScale);
  }
  root.updateMatrixWorld(true);
  let triCount = 0;
  root.traverse((obj) => {
    if (obj.isMesh && obj.geometry) {
      const idx = obj.geometry.index;
      triCount += idx ? idx.count / 3 : obj.geometry.attributes.position.count / 3;
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      for (const m of mats) {
        if (m) {
          if ('envMapIntensity' in m) m.envMapIntensity = 1.45;
          m.needsUpdate = true;
        }
      }
    }
  });
  const box = new THREE.Box3().setFromObject(root);
  const size = new THREE.Vector3();
  const center = new THREE.Vector3();
  box.getSize(size);
  box.getCenter(center);
  const maxDim = Math.max(size.x, size.y, size.z, 0.2);

  document.getElementById('ftrMeta').textContent =
    'Size: ' + size.x.toFixed(2) + 'm (W) × ' + size.y.toFixed(2) + 'm (H) × ' + size.z.toFixed(2) +
    'm (D)   |   Triangles: ' + Math.round(triCount).toLocaleString() + ' / 150,000   |   File: ' + cfg.sizeKb + ' KB';

  const views = [
    { id: 'cMain', pos: [center.x + maxDim * 0.42, center.y + maxDim * 0.28, center.z + maxDim * 1.98], fov: 35 },
    { id: 'cBack', pos: [center.x - maxDim * 0.38, center.y + maxDim * 0.24, center.z - maxDim * 1.98], fov: 35 },
    { id: 'cTop',  pos: [center.x + maxDim * 0.04, center.y + maxDim * 2.18, center.z + maxDim * 0.48], fov: 38 },
  ];

  for (const v of views) {
    const canvas = document.getElementById(v.id);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(2);
    renderer.setSize(w, h, false);
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.25;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x111927);
    const pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.03).texture;

    const key = new THREE.DirectionalLight(0xfff6e5, 2.2);
    key.position.set(4, 6, 5);
    scene.add(key);
    const rim = new THREE.DirectionalLight(0x74d4ff, 1.4);
    rim.position.set(-5, 4, -4);
    scene.add(rim);
    const fill = new THREE.HemisphereLight(0xdceeff, 0x1a2234, 0.9);
    scene.add(fill);

    const grid = new THREE.GridHelper(Math.ceil(maxDim * 2.2), 12, 0x3b688a, 0x223348);
    grid.position.set(center.x, box.min.y, center.z);
    scene.add(grid);

    scene.add(root.clone(true));

    const cam = new THREE.PerspectiveCamera(v.fov, w / h, 0.02, 200);
    cam.position.set(...v.pos);
    cam.lookAt(center);
    renderer.render(scene, cam);
  }

  window.__RENDER_DONE__ = {
    ok: true,
    dimensions_m: [Number(size.x.toFixed(3)), Number(size.y.toFixed(3)), Number(size.z.toFixed(3))],
    triangle_count: Math.round(triCount),
  };
}, undefined, (err) => {
  window.__RENDER_DONE__ = { ok: false, error: String(err) };
});
</script>
</body>
</html>`;

const server = http.createServer((req, res) => {
  const urlPath = (req.url || '/').split('?')[0];
  if (urlPath === '/') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (urlPath === '/model.glb') {
    res.writeHead(200, { 'Content-Type': 'model/gltf-binary' });
    res.end(glbBytes);
    return;
  }
  if (urlPath.startsWith('/three/')) {
    const rel = urlPath.slice('/three/'.length).replace(/\.\./g, '');
    const fp = path.join(THREE_DIR, rel);
    if (fs.existsSync(fp) && fs.statSync(fp).isFile()) {
      const ext = path.extname(fp).toLowerCase();
      const mime =
        ext === '.js' || ext === '.mjs'
          ? 'application/javascript'
          : ext === '.wasm'
            ? 'application/wasm'
            : 'application/octet-stream';
      res.writeHead(200, { 'Content-Type': mime });
      fs.createReadStream(fp).pipe(res);
      return;
    }
  }
  res.writeHead(404);
  res.end('Not found');
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const { port } = server.address();

function detectBrowserExecutable() {
  const candidates = [
    process.env.SPRAYLAND_CHROME_PATH,
    process.env.CHROME_PATH,
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].filter(Boolean);
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return undefined;
}

const exePath = detectBrowserExecutable();
const browser = await chromium.launch({
  ...(exePath ? { executablePath: exePath } : {}),
  headless: true,
  args: ['--use-gl=angle', '--enable-webgl', '--ignore-gpu-blocklist', '--no-sandbox'],
});

try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 760 } });
  await page.addInitScript((cfg) => { window.__CFG__ = cfg; }, {
    title: args.title,
    source: args.source,
    parcel: args.parcel,
    scale: args.scale,
    sizeKb,
  });
  await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => Boolean(window.__RENDER_DONE__), { timeout: 25000 });
  const info = await page.evaluate(() => window.__RENDER_DONE__);
  if (!info.ok) throw new Error(info.error || 'Three.js render failed');
  fs.mkdirSync(path.dirname(path.resolve(args.out)), { recursive: true });
  await page.screenshot({ path: args.out, type: 'png' });
  console.log(JSON.stringify({ ok: true, preview_path: args.out, ...info }, null, 2));
} finally {
  await browser.close();
  server.close();
}
