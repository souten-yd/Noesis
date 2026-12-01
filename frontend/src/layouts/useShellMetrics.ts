/** 殻の高さと下の Safe Area（docs/UI-REDESIGN.md 2.2。ControlDeck #434・#437 と同じ対処）。
 *  - 殻の高さは innerHeight を基準にする（--nh-inner-h。iPhone のホーム画面のアプリで 100dvh が実際より長くなるのを避ける）。
 *  - 下の Safe Area は --cd-safe-area-bottom の分だけ空ける。ただし WebView が短い状態（ホーム画面のアプリで、画面の高さより
 *    innerHeight が短い＝すでにホームバーの上で終わっている）では 0 にする。二重に空けると下が余る。
 *  - キーボードが出たら（visualViewport が innerHeight より KEYBOARD_GAP 以上低い）、殻の高さを visualViewport の高さにして縮める（下の入力欄がキーボードの上に残る）。
 *    iPhone はキーボードが出ても innerHeight が変わらず、文書がずれて入力欄がキーボードに隠れる。キーボードが下の端を覆うので、下の Safe Area は 0。
 *    入力欄は fixed にしない（殻の flex の最後の段）。 */
import { useEffect } from "react";

export const KEYBOARD_GAP = 120;      // visualViewport がこれ以上低ければキーボードが出ているとみなす（URL バーの出入りは 100px 前後まで）
export const SHORT_WEBVIEW_GAP = 4;      // 画面の高さと innerHeight の差がこれより大きければ「短い」

export function isShortWebView(): boolean {
  const standalone = (navigator as unknown as { standalone?: boolean }).standalone === true || matchMedia("(display-mode: standalone)").matches;
  const touch = matchMedia("(pointer: coarse)").matches || navigator.maxTouchPoints > 0;
  const portrait = window.innerHeight >= window.innerWidth;
  const screenH = portrait ? Math.max(window.screen.height, window.screen.width) : Math.min(window.screen.height, window.screen.width);
  return standalone && touch && screenH - window.innerHeight > SHORT_WEBVIEW_GAP;
}

export function useShellMetrics(): void {
  useEffect(() => {
    const root = document.documentElement;
    const vv = window.visualViewport;
    const apply = () => {
      const keyboard = !!vv && window.innerHeight - vv.height >= KEYBOARD_GAP;
      root.style.setProperty("--nh-inner-h", `${keyboard ? Math.round(vv.height) : window.innerHeight}px`);
      if (keyboard || isShortWebView()) root.style.setProperty("--cd-safe-area-bottom", "0px"); else root.style.removeProperty("--cd-safe-area-bottom");
      root.toggleAttribute("data-short-webview", isShortWebView());
      root.toggleAttribute("data-keyboard", keyboard);
      if (keyboard && (vv.offsetTop > 0 || window.scrollY > 0)) window.scrollTo(0, 0);      // iPhone は文書ごとずらして入力欄を見せる。殻が縮むので戻す
    };
    apply();
    window.addEventListener("resize", apply);
    window.addEventListener("orientationchange", apply);
    vv?.addEventListener("resize", apply);
    vv?.addEventListener("scroll", apply);
    return () => {
      window.removeEventListener("resize", apply); window.removeEventListener("orientationchange", apply);
      vv?.removeEventListener("resize", apply); vv?.removeEventListener("scroll", apply);
      root.style.removeProperty("--nh-inner-h"); root.style.removeProperty("--cd-safe-area-bottom"); root.removeAttribute("data-short-webview"); root.removeAttribute("data-keyboard");
    };
  }, []);
}
