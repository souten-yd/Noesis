import { useEffect } from "react";
import { Link, useLocation } from "react-router-dom";
import { destinationOf, sectionOf } from "./nav";
import { prefetchPath, prefetchWhenIdle } from "../routes";

/** まとめた行き先（知識・動き・設定）の上に出る「選ぶ並び」。道は変えず、同じ行き先の中のページを 1 手で行き来する（docs/UI-REDESIGN.md 2.1）。 */
export function SectionSwitch({ compact = false, bar = false }: { compact?: boolean; /** PC: 題名の帯の中に置く（くぼんだ溝に浮いた駒） */ bar?: boolean }) {
  const { pathname } = useLocation();
  const dest = destinationOf(pathname);
  useEffect(() => { if (dest.sections) prefetchWhenIdle(dest.sections.map((x) => x.to)); }, [dest]);      // 同じ行き先の中の画面を、手が空いたら先に読む
  if (!dest.sections) return null;
  const cur = sectionOf(pathname);
  if (bar) return (
    <nav aria-label={`${dest.label}の中`} data-testid="section-switch" className="nh-seg">
      {dest.sections.map((s) => (
        <Link key={s.to} to={s.to} onPointerEnter={() => prefetchPath(s.to)} aria-current={s === cur ? "page" : undefined}>{s.label}</Link>
      ))}
    </nav>
  );
  return (
    <div className={`mx-auto w-full min-w-0 shrink-0 px-3 pt-1.5 md:px-7 md:pt-3 ${compact ? "pb-1.5" : cur?.max ?? "max-w-3xl"}`}>
      <nav aria-label={`${dest.label}の中`} data-testid="section-switch" data-slim className="flex w-full gap-0.5 rounded-xl bg-zinc-100 p-0 dark:bg-zinc-800 md:inline-flex md:w-auto">
        {dest.sections.map((s) => {
          const on = s === cur;
          return (
            <Link key={s.to} to={s.to} onPointerEnter={() => prefetchPath(s.to)} onTouchStart={() => prefetchPath(s.to)} aria-current={on ? "page" : undefined}
              className={`nh-press relative after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] grid h-9 min-w-0 flex-auto place-items-center whitespace-nowrap rounded-xl px-1 text-[13px] sm:px-2 md:flex-none md:px-5 ${on ? "border border-zinc-200 bg-white font-semibold text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100" : "border border-transparent text-zinc-600 dark:text-zinc-400"}`}>{s.label}</Link>
          );
        })}
      </nav>
    </div>
  );
}
