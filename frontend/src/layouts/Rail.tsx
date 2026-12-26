import { Link, useLocation } from "react-router-dom";
import { useLogout } from "../api/auth";
import { relativeTime, useNewsChannels, useNewsSources } from "../api/news";
import { useUpdateNotice } from "../api/update";
import { useWatchChanges } from "../api/watch";
import { Menu } from "../components/ui";
import { useAttention } from "../features/ui/useAttention";
import { prefetchPath } from "../routes";
import { DESTINATIONS, IconMenu, destinationOf } from "./nav";

/** PC（768px〜）の左の棒（docs/design-lux-desktop.md 3 章）。行き先は 5 つだけなので、空いた縦に「書斎の今」を置く:
 *  ①分野の入口（設定のチャンネル → その分野の主題の入口）②見張りの動き（変わった物の名前）③集めている様子（最後に取得した時刻・取得先の数）。
 *  読むのは、今週の画面がすでに読んでいる 3 つ（/news/channels・/watch/changes・/news/sources）。棒は出たままなので、画面を移っても読み直さない。新しい API は無い。
 *  畳んだ姿（64px）は図柄だけ。分野は色の点・見張りと集めている様子は状態の点になる。 */
const warm = (to: string) => ({ onPointerEnter: () => prefetchPath(to), onFocus: () => prefetchPath(to) });

const g = (d: string) => <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d={d} /></svg>;
/** 知識の中の入口（地図・物・出来事・主題）。行き先「知識」を開いてから選ぶ 2 手を、1 手にする。 */
const DOORS: [string, string, JSX.Element][] = [
  ["/map", "知識の地図", g("M12 3l2.2 5.6L20 9.3l-4.4 3.9L17 19l-5-3-5 3 1.4-5.8L4 9.3l5.8-.7z")],
  ["/entities", "物", g("M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9")],
  ["/events", "出来事", g("M5 6h14v14H5zM5 10h14M9 3v4M15 3v4")],
  ["/moc", "主題の入口", g("M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11")],
];
function Doors({ collapsed }: { collapsed: boolean }) {
  const { pathname } = useLocation();
  if (collapsed) return null;
  return (
    <section aria-label="知識の入口" data-testid="rail-doors">
      <p className="lx-nav-h">知識の入口</p>
      {DOORS.map(([to, label, icon]) => (
        <Link key={to} to={to} aria-current={pathname === to || (to !== "/moc" && pathname.startsWith(`${to}/`)) ? "true" : undefined} className="lx-nav-row flex items-center" {...warm(to)}>{icon}<span className="min-w-0 flex-1 truncate">{label}</span></Link>
      ))}
    </section>
  );
}

function Fields({ collapsed }: { collapsed: boolean }) {
  const channels = useNewsChannels().data?.channels ?? [];
  const { pathname } = useLocation();
  if (channels.length === 0) return null;
  return (
    <section aria-label="分野の入口" data-testid="rail-fields">
      {collapsed ? <div className="lx-nav-sep" aria-hidden /> : <p className="lx-nav-h">分野</p>}
      {channels.slice(0, collapsed ? 6 : 8).map((c) => {
        const to = `/moc/channel/${encodeURIComponent(c.id)}`;
        return (
          <Link key={c.id} to={to} title={`${c.name}の入口`} aria-current={pathname === to ? "page" : undefined} className="lx-nav-row nh-rail-field flex items-center" {...warm("/moc")}>
            <i aria-hidden style={{ background: c.color }} /><span className={collapsed ? "sr-only" : "min-w-0 flex-1 truncate"}>{c.name}</span>
          </Link>
        );
      })}
    </section>
  );
}

function Moves({ collapsed }: { collapsed: boolean }) {
  const d = useWatchChanges().data;
  if (!d) return null;
  const moved = d.items.filter((i) => !i.quiet).slice(0, 3);
  if (collapsed) return (
    <Link to="/watch" className="lx-pulse" title={d.watched ? `見張りに動き ${d.changed} 件` : "見張る物を足す"} aria-label={d.watched ? `見張りに動き ${d.changed} 件` : "見張る物を足す"}>
      <i data-tone={d.changed > 0 ? "busy" : undefined} />
    </Link>
  );
  return (
    <section aria-label="見張りの動き" data-testid="rail-moves">
      <p className="lx-nav-h">見張り</p>
      {!d.watched ? (
        <Link to="/watch" className="nh-rail-note" {...warm("/watch")}>気になる物を見張ると、前に見てからの変化だけがここに出ます<span aria-hidden> ›</span></Link>
      ) : moved.length === 0 ? (
        <Link to="/watch" className="nh-rail-note" {...warm("/watch")}>前に見てから、動きはありません</Link>
      ) : moved.map((m) => (
        <Link key={m.thing.id} to="/watch" className="nh-rail-move" {...warm("/watch")}>
          <b className="truncate">{m.thing.name}</b>
          <span className="truncate">{m.change_points[0]?.line ?? `新しい動き ${m.claims.length + m.events.length + m.versions.length} 件`}</span>
        </Link>
      ))}
    </section>
  );
}

/** 集めている様子: 最後に取得した時刻と、動いている取得先の数。取得中は点が宝石の色になる（回さない）。 */
function Gathering({ collapsed }: { collapsed: boolean }) {
  const s = useNewsSources().data;
  if (!s) return null;
  const on = s.sources.filter((x) => !x.skipped).length;
  const tone = s.running ? "busy" : s.last.finished ? "ok" : undefined;
  const when = s.running ? "取得中" : s.last.finished ? `${relativeTime(s.last.finished)}に取得` : "まだ取得していません";
  return (
    <Link to="/sources" data-rail-pulse className="lx-pulse" title={`${when}・取得先 ${on}`} aria-label={`集めている様子: ${when}・取得先 ${on}`} {...warm("/sources")}>
      <i data-tone={tone} />{!collapsed && <><b>{when}</b>{on > 0 && <span>· 取得先 <span className="num">{on}</span></span>}{s.last.finished && s.last.new > 0 && <span>· 新着 <span className="num">{s.last.new}</span></span>}</>}
    </Link>
  );
}

export function Rail({ collapsed, onToggle, username }: { collapsed: boolean; onToggle: () => void; username: string }) {
  const logout = useLogout();
  const update = useUpdateNotice();
  const attention = useAttention();
  const { pathname } = useLocation();
  const here = destinationOf(pathname).id;
  return (
    <aside data-shell-sidebar data-collapsed={collapsed} className="lx-rail hidden shrink-0 flex-col md:flex">
      <div className="flex h-14 shrink-0 items-center gap-1.5 px-3">
        <button type="button" onClick={onToggle} aria-label={collapsed ? "サイドバーを開く" : "サイドバーを閉じる"} aria-expanded={!collapsed}
          className="grid h-10 w-10 shrink-0 place-items-center rounded-[9px] text-zinc-500 hover:bg-zinc-900/5 hover:text-zinc-900 dark:hover:bg-white/5 dark:hover:text-zinc-100"><IconMenu /></button>
        {!collapsed && <img src={`${import.meta.env.BASE_URL}favicon.svg`} alt="" width={22} height={22} className="nh-mark" />}
        {!collapsed && <span className="lx-wordmark truncate uppercase" data-testid="brand">Noesis</span>}
      </div>
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overflow-x-hidden px-3 pb-2">
        <nav aria-label="メニュー" data-primary="" className="grid gap-0.5 pt-1">
          {DESTINATIONS.map((d) => (
            <Link key={d.id} to={d.to} title={d.label} {...warm(d.to)} aria-current={here === d.id ? "page" : undefined} className="lx-nav-row nh-press flex items-center">
              {d.icon}<span className={collapsed ? "sr-only" : "min-w-0 flex-1 truncate"}>{d.label}</span>
              {d.to === "/settings" && (
                <span className={collapsed ? "absolute right-1 top-1 flex" : "ml-auto flex items-center gap-1.5"}>
                  {attention.count > 0 && <span data-testid="nav-attention" role="img" aria-label={`要対応 ${attention.count} 件`} className={`num grid place-items-center rounded-full font-semibold text-white ${collapsed ? "h-3.5 min-w-3.5 px-0.5 text-[9px]" : "h-5 min-w-5 px-1 text-[11px]"} ${attention.level === "error" ? "bg-red-600 dark:bg-red-500" : "bg-amber-600 dark:bg-amber-500"}`}>{attention.count}</span>}
                  {update.data?.available && <span data-testid="update-mark" role="img" aria-label="新しい版があります" title={update.data.message ?? ""} className="nh-live text-accent-600" />}
                </span>
              )}
            </Link>
          ))}
        </nav>
        <Doors collapsed={collapsed} />
        <Fields collapsed={collapsed} />
        {!collapsed && <Moves collapsed={false} />}
        <span className="flex-1" />
        {collapsed && <Moves collapsed />}
        <Gathering collapsed={collapsed} />
      </div>
      <div className="lx-foot shrink-0 p-2">
        <Menu label="利用者のメニュー" testId="user-menu" items={[{ id: "logout", label: "ログアウト", danger: true, onSelect: () => logout.mutate() }]}
          buttonClassName={`nh-press flex min-h-11 w-full items-center gap-2.5 rounded-[9px] text-left hover:bg-zinc-900/5 dark:hover:bg-white/5 ${collapsed ? "justify-center" : "px-2"}`}
          trigger={<><span aria-hidden className="lx-avatar grid h-7 w-7 shrink-0 place-items-center rounded-full font-semibold uppercase">{username.slice(0, 1) || "?"}</span>
            <span className={collapsed ? "sr-only" : "min-w-0 flex-1 truncate text-[13px] text-zinc-700 dark:text-zinc-300"} data-testid="whoami">{username}</span>{!collapsed && <span aria-hidden className="text-zinc-400">⋯</span>}</>} />
      </div>
    </aside>
  );
}
