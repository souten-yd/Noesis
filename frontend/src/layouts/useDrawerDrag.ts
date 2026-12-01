/** 左から出るメニューを、指に付いて動かす（docs/UI-REDESIGN.md 2.2）。☰ を押しても、画面を右へ引いても開く。
 *
 * 手本は Claude アプリ（利用者 2026-11-24「閾値を越えたら発火するだけのフリックは不評」）。useSwipe.ts と同じ決め方:
 * - 最初の LOCK px で横か縦かを決める。縦ならこの部品は何もしない（ページのスクロールに任せる）。
 * - 画面の左右の端 EDGE px（20px）は始点にしない（iPhone の戻る/進むと取り合うため）。マウスは対象外。
 * - 指に付いて動く（進み具合 0〜1）。離したとき、速さが FLICK px/ms 以上ならその向き、そうでなければ半分を越えたかで開閉を決める。
 * - 閉じているときは「右へ」だけ、開いているときは「左へ」だけを受ける。
 * - 始めない所: 入力欄・data-no-swipe・data-swipe-surface（ステーションのカードなど、自分で横に動く所。先頭の間だけ始められ、useSwipe が譲る）・横にスクロールする所・板（Sheet）が開いている間。
 * - 動かすのは transform と opacity だけ。動きを減らす設定では 80ms に縮める。 */
import { useEffect, useRef, type RefObject } from "react";

const EDGE = 20, LOCK = 8, FLICK = 0.45;
const SKIP = "input,textarea,select,[data-no-swipe]";

interface Drag { id: number; x0: number; y0: number; from: 0 | 1; lock: "none" | "x"; p: number; samples: { t: number; x: number }[] }

/** target から上へたどって、横にスクロールできる要素があるか（表・横の列に指を置いたとき、その動きを横取りしない）。 */
function inHorizontalScroller(target: Element | null, stop: Element | null): boolean {
  for (let el = target; el && el !== stop; el = el.parentElement) {
    const o = getComputedStyle(el).overflowX;
    if ((o === "auto" || o === "scroll") && el.scrollWidth > el.clientWidth + 1) return true;
  }
  return false;
}

export function useDrawerDrag({ open, setOpen, enabled, drawer, scrim }: {
  open: boolean; setOpen: (v: boolean) => void; enabled: boolean; drawer: RefObject<HTMLElement>; scrim: RefObject<HTMLElement>;
}) {
  const latest = useRef({ open, setOpen });
  latest.current = { open, setOpen };

  useEffect(() => {
    if (!enabled) return;
    let d: Drag | null = null;
    const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
    const width = () => drawer.current?.offsetWidth || 288;
    const paint = (p: number, animate: boolean) => {
      const a = drawer.current, s = scrim.current;
      if (!a || !s) return;
      const tr = animate ? `${reduced() ? 80 : 220}ms ease-out` : "none";
      a.style.transition = animate ? `translate ${tr}` : "none";      // Tailwind の translate-x-* は個別の translate プロパティを使う
      s.style.transition = animate ? `opacity ${tr}` : "none";
      a.style.translate = `${(p - 1) * width()}px 0`;
      s.style.opacity = String(p);
    };
    const clear = () => {
      for (const el of [drawer.current, scrim.current]) if (el) { el.style.transition = ""; el.style.translate = ""; el.style.opacity = ""; el.style.willChange = ""; }
    };

    const down = (e: PointerEvent) => {
      if (e.pointerType === "mouse" || !e.isPrimary) return;
      const isOpen = latest.current.open;
      const t = e.target as Element | null;
      if (!isOpen) {
        if (e.clientX < EDGE || e.clientX > window.innerWidth - EDGE) return;
        if (t?.closest?.(SKIP) || inHorizontalScroller(t, document.body)) return;
        const surface = t?.closest?.("[data-swipe-surface]");      // 自分で横に動く所（ステーションのカード）は、先頭にいる間だけ始められる
        if (surface && !surface.hasAttribute("data-swipe-first")) return;
        if (document.querySelector("body > [data-testid$='-root']")) return;      // 板（Sheet）が開いている間は始めない
      }
      d = { id: e.pointerId, x0: e.clientX, y0: e.clientY, from: isOpen ? 1 : 0, lock: "none", p: isOpen ? 1 : 0, samples: [{ t: e.timeStamp, x: e.clientX }] };
    };
    const move = (e: PointerEvent) => {
      if (!d || d.id !== e.pointerId) return;
      const dx = e.clientX - d.x0, dy = e.clientY - d.y0;
      if (d.lock === "none") {
        if (Math.abs(dx) < LOCK && Math.abs(dy) < LOCK) return;
        const wrongWay = d.from === 0 ? dx < 0 : dx > 0;
        if (Math.abs(dy) >= Math.abs(dx) || wrongWay) { d = null; return; }
        d.lock = "x";
        for (const el of [drawer.current, scrim.current]) if (el) el.style.willChange = "transform, opacity";
      }
      d.p = Math.min(1, Math.max(0, d.from + dx / width()));
      d.samples.push({ t: e.timeStamp, x: e.clientX });
      if (d.samples.length > 6) d.samples.shift();
      paint(d.p, false);
    };
    const end = (e: PointerEvent, cancelled: boolean) => {
      if (!d || d.id !== e.pointerId) return;
      const cur = d;
      d = null;
      if (cur.lock !== "x") return;
      // 離す直前の 100ms の速さ。止まってから離したとき（その間の動きが無い）は 0 として、半分を越えたかだけで決める
      const recent = cur.samples.filter((s) => e.timeStamp - s.t <= 100);
      const v = recent.length >= 2 && recent[recent.length - 1].t > recent[0].t ? (recent[recent.length - 1].x - recent[0].x) / (recent[recent.length - 1].t - recent[0].t) : 0;
      const next = cancelled ? cur.from === 1 : Math.abs(v) >= FLICK ? v > 0 : cur.p > 0.5;
      // 続けて来る click（リンク）は無かったことにする
      const swallow = (ev: Event) => { ev.preventDefault(); ev.stopPropagation(); };
      window.addEventListener("click", swallow, { capture: true, once: true });
      window.setTimeout(() => window.removeEventListener("click", swallow, true), 60);
      paint(next ? 1 : 0, true);
      latest.current.setOpen(next);
      window.setTimeout(clear, reduced() ? 120 : 280);
    };
    const up = (e: PointerEvent) => end(e, false);
    const cancel = (e: PointerEvent) => end(e, true);
    window.addEventListener("pointerdown", down, { passive: true });
    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("pointerup", up, { passive: true });
    window.addEventListener("pointercancel", cancel, { passive: true });
    return () => {
      window.removeEventListener("pointerdown", down);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
      clear();
    };
  }, [enabled, drawer, scrim]);
}
