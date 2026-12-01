/** 長押し（指・ペン）と右クリック（マウス）で、指の位置にメニューを出すための手の操作（docs/UI-REDESIGN.md 4 章）。
 *
 * - 指を置いて HOLD ms 動かさずにいると onPress(位置)。MOVE px 以上動いたら取り消す（縦のスクロール・横のめくりと取り合わない）。
 * - 長押しが効いたあとに指を離したときの「押した」は打ち消す（メニューを出したのに記事の板まで開かないように）。
 * - マウスは長押しにしない（選択・ドラッグと取り合う）。右クリック（contextmenu）で出す。Android の Chrome は長押しでも contextmenu を送るので、二重に出さない。
 * - iPhone の長押しの吹き出し・文字の選択は CSS（-webkit-touch-callout・user-select）で抑える（returned の style）。 */
import { useRef, type HTMLAttributes, type CSSProperties } from "react";

const HOLD = 500, MOVE = 8;

export function useLongPress(onPress: (at: { x: number; y: number }) => void): HTMLAttributes<HTMLElement> & { style: CSSProperties } {
  const st = useRef<{ id: number; x: number; y: number; timer: ReturnType<typeof setTimeout> | null; fired: boolean }>({ id: -1, x: 0, y: 0, timer: null, fired: false });
  const cancel = () => { const s = st.current; if (s.timer) clearTimeout(s.timer); s.timer = null; };
  /** touch＝指で出したとき。離したあとの「押した」を打ち消す印を付ける（右クリックには付けない。あとの本物のクリックを飲み込まないため）。 */
  const fire = (x: number, y: number, touch: boolean) => { cancel(); st.current.fired = touch; onPress({ x, y }); };
  return {
    style: { WebkitTouchCallout: "none", WebkitUserSelect: "none", userSelect: "none" } as CSSProperties,
    onPointerDown: (e) => {
      if (e.pointerType === "mouse" || !e.isPrimary) return;
      cancel();
      const { clientX: x, clientY: y } = e;
      st.current = { id: e.pointerId, x, y, fired: false, timer: setTimeout(() => fire(x, y, true), HOLD) };
    },
    onPointerMove: (e) => { const s = st.current; if (s.timer && e.pointerId === s.id && Math.hypot(e.clientX - s.x, e.clientY - s.y) > MOVE) cancel(); },
    onPointerUp: cancel,
    onPointerCancel: cancel,
    onContextMenu: (e) => {
      e.preventDefault();
      const touch = st.current.timer !== null || (e.nativeEvent as PointerEvent).pointerType === "touch";      // Android は指の長押しでも contextmenu を送る
      if (!st.current.fired) fire(e.clientX, e.clientY, touch);
    },
    onClickCapture: (e) => { if (st.current.fired) { st.current.fired = false; e.preventDefault(); e.stopPropagation(); } },
  };
}
