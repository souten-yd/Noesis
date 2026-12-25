import { Suspense, useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { useLogout } from "../api/auth";
import { useUpdateNotice } from "../api/update";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { Attention, Menu } from "../components/ui";
import { useAttention } from "../features/ui/useAttention";
import { useNavStyle } from "../features/ui/useUiPrefs";
import { DESTINATIONS, IconMenu, LEGACY_NAV, destinationOf } from "./nav";
import { FindBox } from "./FindBox";
import { ReplicaBanner } from "./ReplicaBanner";
import { SectionSwitch } from "./SectionSwitch";
import { SPLIT, isSplitPath } from "./SplitView";
import { useDrawerDrag } from "./useDrawerDrag";
import { useLegacyMenu, useMediaQuery } from "./useShellHooks";
import { useShellMetrics } from "./useShellMetrics";
import { prefetchPath, prefetchWhenIdle } from "../routes";

/** メニューの行に指・ポインタ・フォーカスが乗ったら、その行き先の画面を先に読む。 */
const warm = (to: string) => ({ onPointerEnter: () => prefetchPath(to), onTouchStart: () => prefetchPath(to), onFocus: () => prefetchPath(to) });

/** 画面の殻（docs/UI-REDESIGN.md 2.2・7 章 1）。
 *  案 A（nav_style="menu"・既定）: 上の行（☰・題・要対応の印）＋主の領域＋下の入力欄「探す」。メニューは左から指に付いて出る。下のタブは置かない。
 *  案 B（nav_style="tabs"）: 下のタブ（行き先 5 つ）＋上の行（☰・要対応の印。メニューも残す）。入力欄はタブの上の段。
 *  PC（md 以上）は案に関係なく左の帯（折りたためる）と、上の検索欄（Ctrl+K / ⌘K で focus）。
 *  高さ: 殻は innerHeight（キーボードが出ているときは visualViewport）基準の縦の flex（#root）。入力欄・下のタブは fixed にせず flex の最後の段。 */
const SIDEBAR_KEY = "nh-sidebar";
function readCollapsed(): boolean {
  try { return localStorage.getItem(SIDEBAR_KEY) === "min"; } catch { return false; }
}

function NavPanel({ compact, onNavigate, username }: { compact: boolean; onNavigate?: () => void; username: string }) {
  const logout = useLogout();
  const update = useUpdateNotice();
  const attention = useAttention();
  const legacy = useLegacyMenu();
  const { pathname } = useLocation();
  const here = destinationOf(pathname).id;
  const row = (active: boolean) => `nh-press group relative flex min-h-11 items-center gap-3 rounded-xl px-3 text-sm font-medium transition-colors ${active ? "bg-accent-600/10 font-semibold text-accent-700 dark:text-accent-300" : "text-zinc-700 hover:bg-zinc-200/60 dark:text-zinc-300 dark:hover:bg-zinc-800"}`;
  const bar = (active: boolean) => <span aria-hidden className={`absolute left-0 top-1/2 h-5 w-1 -translate-y-1/2 rounded-full bg-accent-600 transition-opacity dark:bg-accent-400 ${active ? "opacity-100" : "opacity-0"}`} />;
  const marks = (to: string) => to === "/settings" && (
    <span className="ml-auto flex items-center gap-1.5">
      {attention.count > 0 && <span data-testid="nav-attention" role="img" aria-label={`要対応 ${attention.count} 件`} className={`num grid h-5 min-w-5 place-items-center rounded-full px-1 text-[11px] font-semibold text-white ${attention.level === "error" ? "bg-red-600 dark:bg-red-500" : "bg-amber-600 dark:bg-amber-500"}`}>{attention.count}</span>}
      {update.data?.available && <span data-testid="update-mark" role="img" aria-label="新しい版があります" title={update.data.message ?? ""} className="nh-live text-accent-600" />}
    </span>
  );
  return (
    <div className="flex h-full flex-col">
      <nav aria-label="メニュー" className="flex-1 space-y-0.5 p-2">
        {legacy ? LEGACY_NAV.map((n, i) => (
          <div key={n.to}>
            {n.group && (compact ? i > 0 && <div aria-hidden className="mx-3 my-1.5 h-px bg-zinc-200 dark:bg-zinc-800" />
              : <p className="px-3 pb-1 pt-3 text-[10px] font-bold tracking-[0.18em] text-zinc-400 dark:text-zinc-500">{n.group}</p>)}
            <NavLink to={n.to} end={n.end} onClick={onNavigate} title={n.label} {...warm(n.to)} className={({ isActive }) => row(isActive)}>
              {({ isActive }) => (<>{bar(isActive)}{n.icon}<span className={compact ? "sr-only" : ""}>{n.label}</span>{marks(n.to)}</>)}
            </NavLink>
          </div>
        )) : DESTINATIONS.map((d) => (
          <Link key={d.id} to={d.to} onClick={onNavigate} title={d.label} {...warm(d.to)} aria-current={here === d.id ? "page" : undefined} className={row(here === d.id)}>
            {bar(here === d.id)}{d.icon}<span className={compact ? "sr-only" : ""}>{d.label}</span>{marks(d.to)}
          </Link>
        ))}
      </nav>
      {!compact && (
        <div className="border-t border-zinc-200/80 p-2 dark:border-zinc-800/80">
          <Menu label="利用者のメニュー" testId="user-menu" items={[{ id: "logout", label: "ログアウト", danger: true, onSelect: () => logout.mutate() }]}
            buttonClassName="nh-press flex min-h-11 w-full items-center gap-2 rounded-xl px-3 text-left hover:bg-zinc-200/60 dark:hover:bg-zinc-800"
            trigger={<><span className="min-w-0 flex-1 truncate text-sm text-zinc-700 dark:text-zinc-300" data-testid="whoami">{username}</span><span aria-hidden className="text-zinc-400">▾</span></>} />
        </div>
      )}
    </div>
  );
}

export function AppLayout({ username }: { username: string }) {
  const updateNotice = useUpdateNotice();
  const attention = useAttention();
  const [navStyle] = useNavStyle();
  const desktop = useMediaQuery("(min-width: 768px)");
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [drawer, setDrawer] = useState(false);
  const location = useLocation();
  const menuButton = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLElement>(null);
  const scrimRef = useRef<HTMLDivElement>(null);
  useShellMetrics();
  useEffect(() => prefetchWhenIdle(DESTINATIONS.map((d) => d.to)), []);      // 行き先 5 つの画面を、手が空いたら先に読む
  const findInput = useRef<HTMLInputElement>(null);
  useEffect(() => {      // Ctrl+K / ⌘K で探す欄へ
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") { e.preventDefault(); findInput.current?.focus(); return; }
      // 「/」でも探す欄へ（入力中・板が開いている間は文字として打てる）
      const t = e.target as HTMLElement | null;
      if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey && !(t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) && !document.querySelector("[role=dialog][aria-modal=true]:not([inert])")) { e.preventDefault(); findInput.current?.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useDrawerDrag({ open: drawer, setOpen: setDrawer, enabled: !desktop, drawer: drawerRef, scrim: scrimRef });

  const toggleSidebar = () => {
    const next = !collapsed;
    setCollapsed(next);
    try { localStorage.setItem(SIDEBAR_KEY, next ? "min" : "full"); } catch { /* 覚えられなくても動く */ }
  };
  useEffect(() => setDrawer(false), [location.pathname]);
  useEffect(() => {
    if (!drawer) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { setDrawer(false); menuButton.current?.focus(); } };
    window.addEventListener("keydown", onKey);
    drawerRef.current?.querySelector<HTMLElement>("a,button")?.focus({ preventScroll: true });
    return () => window.removeEventListener("keydown", onKey);
  }, [drawer]);
  useEffect(() => { if (desktop) setDrawer(false); }, [desktop]);

  const iconBtn = "grid h-11 w-11 shrink-0 place-items-center rounded-xl text-zinc-600 hover:bg-zinc-200/60 dark:text-zinc-300 dark:hover:bg-zinc-800";
  const here = destinationOf(location.pathname).id;
  const tabs = navStyle === "tabs";
  const split = useMediaQuery(SPLIT) && isSplitPath(location.pathname);      // PC の一覧と詳細の 2 列（出来事・物）。欄ごとにスクロールする
  const fill = location.pathname === "/map" || split;      // 知識の地図は主の領域いっぱい（余白なし・スクロールしない。段 5）
  // 横の動きは自分で受ける（メニューを引く）。縦のスクロールだけブラウザに任せる。
  const panY = { touchAction: "pan-y pinch-zoom" } as const;
  return (
    <div className="flex h-full overflow-hidden" data-nav-style={navStyle}>
      {/* PC: 折りたためる左の帯（☰ で開閉。状態は端末に覚える。案 A・B に関係なく同じ） */}
      <aside data-shell-sidebar data-collapsed={collapsed}
        className={`hidden shrink-0 flex-col border-r border-zinc-200/80 bg-zinc-100/60 transition-[width] duration-200 ease-out motion-reduce:transition-none dark:border-zinc-800/80 dark:bg-zinc-900/60 md:flex ${collapsed ? "w-[60px]" : "w-64"}`}>
        <div className="safe-top flex h-14 items-center gap-1 px-2">
          <button type="button" onClick={toggleSidebar} aria-label={collapsed ? "サイドバーを開く" : "サイドバーを閉じる"} aria-expanded={!collapsed} className={iconBtn}><IconMenu /></button>
          {!collapsed && <span className="truncate text-base font-bold tracking-tight" data-testid="brand">Noesis</span>}
        </div>
        <div className="min-h-0 flex-1"><NavPanel compact={collapsed} username={username} /></div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        {/* 携帯の上の行: ☰・名前・要対応の印。PC では左の帯が担うので出さない */}
        <header data-shell-topbar style={panY} className="safe-top sticky top-0 z-30 shrink-0 border-b border-zinc-200/80 bg-zinc-50/85 backdrop-blur dark:border-zinc-800/80 dark:bg-zinc-950/85 md:hidden">
          <div className="flex h-14 items-center gap-1 px-3">
            <button ref={menuButton} type="button" onClick={() => setDrawer(true)} aria-label="メニューを開く" aria-haspopup="dialog" aria-expanded={drawer} className={`${iconBtn} relative -ml-1.5`}><IconMenu />{updateNotice.data?.available && <span data-testid="update-mark-menu" aria-hidden className="absolute right-2 top-2 h-2.5 w-2.5 rounded-full bg-accent-600 ring-2 ring-zinc-50 dark:ring-zinc-950" />}</button>
            <span className="min-w-0 flex-1 truncate pl-1 text-lg font-bold tracking-tight" data-testid="brand">Noesis</span>
            {!desktop && <Attention items={attention.items} />}
          </div>
        </header>
        {/* PC: 上の検索欄（Ctrl+K）と要対応の印 */}
        {desktop && (
          <div data-shell-pcbar className="flex h-14 shrink-0 items-center gap-4 border-b border-zinc-200/80 px-7 dark:border-zinc-800/80">
            <FindBox variant="top" inputRef={findInput} />
            <Attention items={attention.items} />
          </div>
        )}
        <ReplicaBanner />
        <main data-shell-main data-fill={fill || undefined} style={panY} className={`@container min-h-0 flex-1 overflow-x-hidden ${fill ? "flex flex-col overflow-y-hidden" : "overflow-y-auto overscroll-contain"}`}>
          <SectionSwitch compact={fill} />
          <ErrorBoundary resetKey={location.pathname}>
            <Suspense fallback={<div role="status" aria-label="読み込み中" className="grid min-h-40 place-items-center text-sm text-zinc-500"><span className="nh-live text-accent-500" /></div>}><Outlet /></Suspense>
          </ErrorBoundary>
        </main>
        {/* 携帯: 下の入力欄「探す」。flex の最後の段（fixed にしない）。案 A は下の Safe Area を自分で持つ。案 B ではタブの上の段 */}
        {!desktop && <div data-shell-dock className={tabs ? "" : "safe-bottom"}><FindBox variant="dock" inputRef={findInput} /></div>}
        {/* 案 B: 下のタブ。fixed にせず、縦の flex の最後の段（WebView が短くても切れない）。下の Safe Area は --cd-safe-area-bottom の分だけ */}
        {tabs && (
          <nav aria-label="行き先" data-testid="bottom-tabs" className="safe-bottom flex shrink-0 border-t border-zinc-200/80 bg-zinc-50 dark:border-zinc-800/80 dark:bg-zinc-950 md:hidden">
            {DESTINATIONS.map((d) => (
              <Link key={d.id} to={d.to} {...warm(d.to)} aria-current={here === d.id ? "page" : undefined} data-testid={`tab-${d.id}`}
                className={`nh-press relative flex min-h-[54px] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 text-[11px] ${here === d.id ? "font-semibold text-accent-700 dark:text-accent-300" : "text-zinc-600 dark:text-zinc-400"}`}>
                {d.icon}<span className="truncate">{d.label}</span>
                {d.id === "settings" && attention.count > 0 && <span aria-hidden className="absolute right-[calc(50%-18px)] top-1.5 h-2 w-2 rounded-full bg-red-600 dark:bg-red-400" />}
              </Link>
            ))}
          </nav>
        )}
      </div>

      {/* 携帯: 左から出るメニュー（☰・右へ引く。指に付いて動く） */}
      <div className={`fixed inset-0 z-50 md:hidden ${drawer ? "" : "pointer-events-none"}`} aria-hidden={!drawer}>
        <div ref={scrimRef} style={panY} onClick={() => setDrawer(false)} className={`absolute inset-0 bg-black/40 transition-opacity motion-reduce:transition-none ${drawer ? "opacity-100" : "opacity-0"}`} />
        <aside ref={drawerRef} role="dialog" aria-modal="true" aria-label="メニュー" data-testid="nav-drawer" style={panY} {...(drawer ? {} : ({ inert: "" } as object))}
          className={`safe-top safe-bottom absolute inset-y-0 left-0 flex w-72 max-w-[85%] flex-col bg-zinc-50 shadow-xl transition-transform duration-200 motion-reduce:transition-none dark:bg-zinc-950 ${drawer ? "translate-x-0" : "-translate-x-full"}`}>
          <div className="flex h-14 items-center justify-between px-3">
            <span className="text-lg font-bold tracking-tight">Noesis</span>
            <button type="button" onClick={() => { setDrawer(false); menuButton.current?.focus(); }} aria-label="メニューを閉じる" className={iconBtn}>×</button>
          </div>
          <div style={panY} className="min-h-0 flex-1 overflow-y-auto"><NavPanel compact={false} username={username} onNavigate={() => setDrawer(false)} /></div>
        </aside>
      </div>
    </div>
  );
}
