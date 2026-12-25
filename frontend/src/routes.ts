/** 画面の先読み。画面ごとの分割（App.tsx の lazy）で、開いた画面の分だけ読むようにした。その代わり、押してから待たせないように:
 *  最初の描画が落ち着いたら行き先 5 つの画面を、メニューや選ぶ並びに指・ポインタが乗ったらその画面を、裏で読んでおく。
 *  import() の先は App.tsx の lazy と同じファイル（同じ束になる）。画面を足したら両方に足す。
 *  読み込みの失敗（更新のあとの古い画面）は lib/freshBuild.ts が 1 回だけ読み直す。 */
const BY_PATH: [string, () => Promise<unknown>][] = [      // 道の前置き → 画面。上から順に当てる
  ["/find", () => import("./pages/Find")], ["/map", () => import("./pages/KnowledgeMap")], ["/entities", () => import("./pages/Entities")],
  ["/events", () => import("./pages/Events")], ["/moc", () => import("./pages/Moc")], ["/watch", () => import("./pages/Watch")],
  ["/analytics", () => import("./pages/Analytics")], ["/board", () => import("./pages/Board")],
  ["/settings/", () => import("./pages/SettingsItem")], ["/settings", () => import("./pages/Settings")], ["/sources", () => import("./pages/NewsSources")],
  ["/diagnostics", () => import("./pages/Diagnostics")], ["/pitfalls", () => import("./pages/Pitfalls")], ["/skills", () => import("./pages/Skills")],
];

/** その道の画面を裏で読んでおく（すでに読んでいれば何もしない。失敗は黙って捨てる＝開くときにもう一度読む）。 */
export function prefetchPath(path: string): void {
  const hit = BY_PATH.find(([base]) => path === base || path.startsWith(base.endsWith("/") ? base : `${base}/`) || path.startsWith(`${base}?`));
  if (hit) void hit[1]().catch(() => undefined);
}

/** 最初の描画が落ち着いてから、画面を 1 つずつ先に読む（通信を節約する設定の端末ではしない）。 */
export function prefetchWhenIdle(paths: string[]): void {
  const conn = (navigator as unknown as { connection?: { saveData?: boolean } }).connection;
  if (conn?.saveData) return;
  const idle = (fn: () => void) => ("requestIdleCallback" in window ? window.requestIdleCallback(fn, { timeout: 4000 }) : setTimeout(fn, 1500));
  let i = 0;
  const next = () => { if (i < paths.length) { prefetchPath(paths[i++]); idle(next); } };
  idle(next);
}
