import { useSyncExternalStore } from "react";

/** CSS のメディアクエリが合っているか（PC の幅かどうか）。 */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (cb) => { const m = matchMedia(query); m.addEventListener("change", cb); return () => m.removeEventListener("change", cb); },
    () => matchMedia(query).matches,
    () => false,
  );
}
