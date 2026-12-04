// 知識の地図の画面の測定（backend/tools/map_bench.py が呼ぶ。単独でも `node scripts/map-bench.mjs spec.json`）。
// spec: { url, user, password, browser, settings_path, cases: [{ size, limits }] }。外へは出ない（url は 127.0.0.1 の測定用サーバー）。
// 点の数ごとに settings.json の map.limits を書き換え（サーバーは呼ぶたびに読む）、地図を開いて測る:
//   draw_s   = 画面を開いてから data-drawn（最初の絵が出てサイズ調整が済んだ）まで
//   p50/p95/mean = 拡大（ホイール）とドラッグの間の requestAnimationFrame の間隔（ms）。fps_move = 1000 / 平均（固まった 1 コマが平均に効く）
//   heap_mb  = ブラウザの JS ヒープ（chromium のみ。ほかは null）
//   stages   = 開いてからの段ごとの時刻（ms）: api（全体の地図の応答が届く）・build0/build1（配置の組み立ての前後）・draw0（グラフへ入れ始め）・drawn（描き終わり）。api_kb は届いた大きさ（圧縮後）
// spec.viewport = [幅, 高さ]（既定 1280×800。768 未満は携帯として開く＝タッチ・画素の密度 3）。spec.cpu = CPU を何分の 1 に遅くするか（既定 1。携帯の目安は 4）。
// 最後の行に JSON の配列を出す。
import { chromium, firefox, webkit } from "@playwright/test";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

const spec = JSON.parse(readFileSync(process.argv[2], "utf8"));
const engine = { chromium, firefox, webkit }[spec.browser] ?? chromium;
// chromium の描画: gpu（既定。Vulkan の実 GPU）か swiftshader（ソフトウェア＝GPU の無い機器の下限の目安）
const GL = { gpu: ["--use-angle=vulkan", "--enable-features=Vulkan", "--use-gl=angle", "--ignore-gpu-blocklist"], swiftshader: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"] };
const args = spec.browser === "chromium" ? [...(GL[spec.gl] ?? GL.gpu), "--enable-precise-memory-info"] : [];
const browser = await engine.launch({ args });
const [vw, vh] = spec.viewport ?? [1280, 800];
const phone = vw < 768;
const ctx = await browser.newContext({ viewport: { width: vw, height: vh }, locale: "ja-JP", ...(phone ? { hasTouch: true, isMobile: true, deviceScaleFactor: 3 } : {}) });
const login = await ctx.request.post(`${spec.url}/api/v1/auth/login`, { data: { username: spec.user, password: spec.password }, headers: { Origin: spec.url } });
if (!login.ok()) throw new Error(`ログインできません: ${login.status()}`);
const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.floor(s.length * p))] : 0; };

const out = [];
for (const c of spec.cases) {
  let cfg = {};
  try { cfg = JSON.parse(readFileSync(spec.settings_path, "utf8").trim() || "{}"); } catch { cfg = {}; }
  cfg.map = { ...(cfg.map ?? {}), limits: c.limits };
  mkdirSync(path.dirname(spec.settings_path), { recursive: true });
  writeFileSync(spec.settings_path, JSON.stringify(cfg));
  const page = await ctx.newPage();
  page.on("response", (r) => { if (r.status() >= 400) console.error("HTTP", r.status(), r.url().slice(-80)); });
  page.on("console", (m) => { if (m.type() === "error") console.error("console.error", m.text().slice(0, 200)); });
  page.on("pageerror", (e) => console.error("pageerror", String(e).slice(0, 200)));
  try {
    if ((spec.cpu ?? 1) > 1 && spec.browser === "chromium") await (await ctx.newCDPSession(page)).send("Emulation.setCPUThrottlingRate", { rate: spec.cpu });
    const t0 = Date.now();
    await page.goto(`${spec.url}/map`, { waitUntil: "load" });
    await page.locator("[data-testid=map-canvas][data-drawn]").waitFor({ timeout: 25_000, state: "attached" });
    const draw_s = (Date.now() - t0) / 1000;
    const first = await page.evaluate(() => { const el = document.querySelector("[data-testid=map-canvas]"); return { nodes: Number(el.getAttribute("data-nodes")), drawn: Number(el.getAttribute("data-drawn")) }; });
    await page.locator("[data-testid=map-canvas][data-full]").waitFor({ timeout: 60_000, state: "attached" }).catch(() => {});      // 続きの全体が入るまで（古い版は data-full が無いので待たない）
    const stages = await page.evaluate(() => {
      const at = (n) => { const m = performance.getEntriesByName(n, "mark"); return m.length ? Math.round(m[0].startTime) : null; };      // 同じ名前が 2 回あれば最初（最初の 1 枚）
      const r = performance.getEntriesByType("resource").find((x) => x.name.includes("/things/map/overview"));
      return { api: r ? Math.round(r.responseEnd) : null, api_ms: r ? Math.round(r.responseEnd - r.requestStart) : null, api_kb: r ? Math.round(r.transferSize / 1024) : null,
        build0: at("map:build0"), build1: at("map:build1"), draw0: at("map:draw0"), more0: at("map:more0"), full: Number(document.querySelector("[data-testid=map-canvas]").getAttribute("data-full")) || null };
    });
    stages.drawn = first.drawn;
    const shown = await page.evaluate(() => { const el = document.querySelector("[data-testid=map-canvas]"); return { n: Number(el.getAttribute("data-nodes")), e: Number(el.getAttribute("data-edges")) }; });
    await page.evaluate(() => {
      window.__frames = [];
      let last = performance.now();
      const loop = (t) => { window.__frames.push(t - last); last = t; window.__raf = requestAnimationFrame(loop); };
      window.__raf = requestAnimationFrame(loop);
    });
    const box = await page.locator("[data-testid=map-canvas]").boundingBox();
    const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
    await page.mouse.move(cx, cy);
    for (let i = 0; i < 12; i += 1) { await page.mouse.wheel(0, -240); await page.waitForTimeout(40); }      // 拡大
    await page.mouse.down();
    for (let i = 0; i < 30; i += 1) { await page.mouse.move(cx + i * 6, cy + i * 3); }      // ドラッグ
    await page.mouse.up();
    for (let i = 0; i < 12; i += 1) { await page.mouse.wheel(0, 240); await page.waitForTimeout(40); }      // 縮小
    const frames = await page.evaluate(() => { cancelAnimationFrame(window.__raf); return window.__frames.slice(2); });
    const renderer = await page.evaluate(() => { try { const gl = document.createElement("canvas").getContext("webgl"); const e = gl.getExtension("WEBGL_debug_renderer_info"); return e ? gl.getParameter(e.UNMASKED_RENDERER_WEBGL) : "?"; } catch { return "?"; } });
    const heap = await page.evaluate(() => (performance.memory ? performance.memory.usedJSHeapSize / 1048576 : null));
    const p50 = pct(frames, 0.5), p95 = pct(frames, 0.95), mean = frames.reduce((a, b) => a + b, 0) / Math.max(1, frames.length);
    out.push({ size: c.size, stages, first_nodes: first.nodes, shown_nodes: shown.n, shown_edges: shown.e, draw_s: Number(draw_s.toFixed(2)), p50_ms: Number(p50.toFixed(1)), p95_ms: Number(p95.toFixed(1)), mean_ms: Number(mean.toFixed(1)), fps_move: mean ? Number((1000 / mean).toFixed(1)) : 0, frames: frames.length, renderer, heap_mb: heap === null ? null : Number(heap.toFixed(0)) });
    if (spec.shots) { mkdirSync(spec.shots, { recursive: true }); await page.screenshot({ path: path.join(spec.shots, `map-${c.size}-${vw}.png`) }).catch(() => {}); }
    console.error(`点 ${c.size}: 描画 ${draw_s.toFixed(2)}s・P50 ${p50.toFixed(1)}ms・P95 ${p95.toFixed(1)}ms`);
  } catch (e) {
    if (spec.shots) await page.screenshot({ path: path.join(spec.shots, `fail-${c.size}.png`) }).catch(() => {});
    console.error("URL", page.url(), "本文", (await page.evaluate(() => document.body.innerText).catch(() => "")).slice(0, 300));
    out.push({ size: c.size, error: String(e).slice(0, 200) });
  } finally {
    await page.close();
  }
}
await browser.close();
console.log(JSON.stringify(out));
