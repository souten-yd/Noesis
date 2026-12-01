import { useSyncExternalStore } from "react";
import { readLegacyMenu } from "./nav";

/** CSS のメディアクエリが合っているか（PC の幅かどうか）。 */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (cb) => { const m = matchMedia(query); m.addEventListener("change", cb); return () => m.removeEventListener("change", cb); },
    () => matchMedia(query).matches,
    () => false,
  );
}

/** 「前のメニューに戻す」が入っているか（端末に覚える）。 */
export function useLegacyMenu(): boolean {
  return useSyncExternalStore(
    (cb) => { window.addEventListener("nh-legacy-menu", cb); window.addEventListener("storage", cb); return () => { window.removeEventListener("nh-legacy-menu", cb); window.removeEventListener("storage", cb); }; },
    readLegacyMenu,
    () => false,
  );
}
