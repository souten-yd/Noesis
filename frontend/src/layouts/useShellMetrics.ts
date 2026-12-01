/** 殻の高さと下の Safe Area（docs/UI-REDESIGN.md 2.2。ControlDeck #434・#437 と同じ対処）。
 *  - 殻の高さは innerHeight を基準にする（--nh-inner-h。iPhone のホーム画面のアプリで 100dvh が実際より長くなるのを避ける）。
 *  - 下の Safe Area は --cd-safe-area-bottom の分だけ空ける。ただし WebView が短い状態（ホーム画面のアプリで、画面の高さより
 *    innerHeight が短い＝すでにホームバーの上で終わっている）では 0 にする。二重に空けると下が余る。 */
import { useEffect } from "react";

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
    const apply = () => {
      root.style.setProperty("--nh-inner-h", `${window.innerHeight}px`);
      if (isShortWebView()) root.style.setProperty("--cd-safe-area-bottom", "0px"); else root.style.removeProperty("--cd-safe-area-bottom");
      root.toggleAttribute("data-short-webview", isShortWebView());
    };
    apply();
    window.addEventListener("resize", apply);
    window.addEventListener("orientationchange", apply);
    return () => {
      window.removeEventListener("resize", apply); window.removeEventListener("orientationchange", apply);
      root.style.removeProperty("--nh-inner-h"); root.style.removeProperty("--cd-safe-area-bottom"); root.removeAttribute("data-short-webview");
    };
  }, []);
}
