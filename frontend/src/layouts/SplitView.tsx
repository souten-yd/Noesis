/** PC（1280px 以上）の「一覧と詳細の 2 列」（docs/design-pc-layout.md 2.3）。出来事・物で使う。
 *  左に一覧（幅は固定）・右に選んだ 1 件。2 つの欄は別々にスクロールする（殻の main は fill＝スクロールしない）。
 *  携帯・狭い PC では使わない（一覧のページと詳細のページを行き来する、今までどおりの形）。
 *  キー: j / k（↓ / ↑ ではない。スクロールと取り合わないため）で前後の行を開く。行は data-kb-row を付けたリンク。 */
import { useEffect, useRef, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { EmptyState } from "../components/ui";

export const SPLIT = "(min-width: 1280px)";
/** 2 列にする道（殻が main を fill にするのに使う）。 */
export const isSplitPath = (path: string) => /^\/(events|entities)(\/|$)/.test(path);

const typing = (el: EventTarget | null) => el instanceof HTMLElement && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName));

export function SplitView({ list, detail, label, emptyTitle, emptyHint, overview }: { list: ReactNode; detail: ReactNode | null; label: string; emptyTitle: string; emptyHint: string; /** 何も選んでいないときに右へ出す「まとめ」（無ければ案内だけ） */ overview?: ReactNode }) {
  const listRef = useRef<HTMLDivElement>(null);
  const { pathname } = useLocation();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || (e.key !== "j" && e.key !== "k")) return;
      if (document.querySelector("[role=dialog][aria-modal=true]:not([inert])")) return;      // 板・メニューが開いている間は動かさない
      const rows = [...(listRef.current?.querySelectorAll<HTMLElement>("[data-kb-row]") ?? [])];
      if (!rows.length) return;
      let at = rows.findIndex((r) => r === document.activeElement);
      if (at < 0) at = rows.findIndex((r) => r.getAttribute("aria-current") === "page");
      const next = at < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, at + (e.key === "j" ? 1 : -1)));
      e.preventDefault();
      rows[next].focus({ preventScroll: true });
      rows[next].scrollIntoView({ block: "nearest" });
      rows[next].click();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  return (
    <div data-testid="split-view" className="nh-split flex min-h-0 flex-1 border-t border-zinc-200/80 dark:border-zinc-800/80">
      <div ref={listRef} data-testid="split-list" role="region" aria-label={label} title="j / k で前後の行を開けます"
        className="nh-split-list @container w-[400px] shrink-0 overflow-y-auto overscroll-contain border-r border-zinc-200/80 dark:border-zinc-800/80 min-[1600px]:w-[460px]">{list}</div>
      <div key={pathname} data-testid="split-detail" className="nh-split-detail @container min-w-0 flex-1 overflow-y-auto overscroll-contain">
        {detail ?? overview ?? <div className="mx-auto max-w-md p-10"><EmptyState testId="split-empty" title={emptyTitle} hint={emptyHint} /></div>}
      </div>
    </div>
  );
}
