import type { ReactNode } from "react";
import { useExpertOn } from "../ui/useUiPrefs";

/** 設定 → ニュースの共通の見た目（カード・入力・ボタン）。 */
export const card = "nh-card rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5";
export const field = "h-11 min-w-0 rounded-lg border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900";
export const ghost = "min-h-11 rounded-lg border border-zinc-300 px-3 text-xs font-medium hover:border-zinc-400 disabled:opacity-40 dark:border-zinc-700";
export const primary = "min-h-11 rounded-lg bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40";

export function Card({ id, title, hint, children }: { id: string; title: string; hint?: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className={card}>
      <h2 id={id} className="text-sm font-semibold text-zinc-500">{title}</h2>
      {hint && <p className="mt-1 text-xs leading-relaxed text-zinc-400">{hint}</p>}
      <div className="mt-3 space-y-3">{children}</div>
    </section>
  );
}


/** エキスパートのときだけ出す細かい項目（全体のエキスパートモードに従う。docs/UI-REDESIGN.md 2.3）。切のときは何も出さない。
 *  以前の「詳細（エキスパート）」の折りたたみ（カードごとに 13 か所）の代わり。 */
export function ExpertBlock({ testId, children }: { testId: string; children: ReactNode }) {
  const on = useExpertOn();
  if (!on) return null;
  return (
    <div data-testid={testId} className="space-y-3 rounded-xl border border-dashed border-zinc-300 px-3 py-3 dark:border-zinc-700">
      <p className="text-[11px] font-semibold text-zinc-500">エキスパート</p>
      {children}
    </div>
  );
}
