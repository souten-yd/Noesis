/** 常駐を更新したあと、開いたままの画面（とくに iPhone のホーム画面のアプリ）が古いまま壊れないようにする（2026-12-01）。
 *
 * 1. 画面のファイルは作り直すたびに名前が変わり、古いファイルは消える。古い画面が後から部品を読もうとすると失敗する
 *    （Vite の `vite:preloadError`）。そのときは 1 回だけ読み直す（同じ版で何度も繰り返さない）。
 * 2. 画面に戻ってきたとき（visibilitychange）に、いまの index.html が指す入口のファイル名を見て、
 *    自分と違えば新しい版が入っているので読み直す。入力中（文字の欄に focus）なら読み直さない。
 *    index.html は no-cache で軽い（約 1 KB）。戻ってきたときだけ・最短 60 秒に 1 回だけ問い合わせる。
 */
const KEY = "nh-reloaded-for";

function currentEntry(): string {
  const el = document.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/index-"]');
  return el ? new URL(el.src, location.href).pathname : "";
}

function reloadOnce(reason: string): void {
  const mark = `${currentEntry()}|${reason}`;
  if (sessionStorage.getItem(KEY) === mark) return;      // 同じ版・同じ理由で 2 回目は読み直さない（繰り返しの防止）
  sessionStorage.setItem(KEY, mark);
  location.reload();
}

function typing(): boolean {
  const el = document.activeElement as HTMLElement | null;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);
}

let lastCheck = 0;
export async function newerBuildAvailable(fetcher: typeof fetch = fetch): Promise<boolean> {
  const mine = currentEntry();
  if (!mine) return false;          // 開発中（vite dev）は入口の名前が無い
  const res = await fetcher("/", { cache: "no-store", credentials: "same-origin" });
  if (!res.ok) return false;
  const m = (await res.text()).match(/\/assets\/index-[^"']+\.js/);
  return !!m && m[0] !== mine;
}

export function installFreshBuild(): void {
  window.addEventListener("vite:preloadError", (event) => {
    event.preventDefault();
    reloadOnce("preload");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || typing()) return;
    const now = Date.now();
    if (now - lastCheck < 60_000) return;
    lastCheck = now;
    newerBuildAvailable().then((newer) => { if (newer && !typing()) reloadOnce("newer"); }).catch(() => undefined);
  });
}
