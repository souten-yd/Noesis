import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type HTMLAttributes, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { Link, useNavigate } from "react-router-dom";
import { ENTITY_TYPE_COLOR, ENTITY_TYPE_COLOR_DARK, ENTITY_TYPE_LABEL, type EntityType } from "../api/news";
import { useToasts } from "../stores";

// ---- トースト ----
export function Toasts() {
  const toasts = useToasts((s) => s.toasts);
  const dismiss = useToasts((s) => s.dismiss);
  if (toasts.length === 0) return null;
  const colors = {
    success: "border-emerald-300 dark:border-emerald-800",
    error: "border-red-300 dark:border-red-800",
    info: "border-zinc-300 dark:border-zinc-700",
  };
  return createPortal(
    <div className="pointer-events-none fixed inset-x-0 bottom-6 z-[60] flex flex-col items-center gap-2 px-4" data-testid="toasts">
      {toasts.map((t) => t.action ? (
        <div key={t.id} role="status"
          className={`pointer-events-auto flex max-w-full items-center gap-1 rounded-xl border bg-white py-1 pl-4 pr-1 text-sm shadow-lg dark:bg-zinc-800 ${colors[t.kind]}`}>
          <span className="min-w-0 flex-1">{t.message}</span>
          <button type="button" onClick={() => { t.action!.onClick(); dismiss(t.id); }}
            className="min-h-11 shrink-0 rounded-lg px-3 font-semibold text-accent-700 hover:bg-accent-50 dark:text-accent-400 dark:hover:bg-accent-600/15">
            {t.action.label}
          </button>
        </div>
      ) : (
        <button key={t.id} role="status" onClick={() => dismiss(t.id)}
          className={`pointer-events-auto max-w-full rounded-xl border bg-white px-4 py-2.5 text-sm shadow-lg dark:bg-zinc-800 ${colors[t.kind]}`}>
          {t.message}
        </button>
      ))}
    </div>,
    document.body,
  );
}

// ---- スパークライン（軽量インライン SVG）----
export function Sparkline({ values, max = 100, className = "", fill = false, heightClass = "h-7" }: {
  values: (number | null)[]; max?: number; className?: string; fill?: boolean; heightClass?: string;
}) {
  const w = 100;
  const h = 28;
  const pts = values
    .map((v, i) => {
      if (v == null) return null;
      const x = (i / Math.max(1, values.length - 1)) * w;
      const y = h - (Math.min(v, max) / max) * h;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .filter(Boolean)
    .join(" ");
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" className={`block w-full ${heightClass} ${className}`} aria-hidden>
      {pts && fill && <polygon points={`0,${h} ${pts} ${w},${h}`} fill="currentColor" opacity="0.1" />}
      {pts && <polyline points={pts} pathLength={1} className="nh-draw" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />}
    </svg>
  );
}

// ---- スケルトン ----
export function Skeleton({ className = "" }: { className?: string }) {
  return <div className={`nh-skel ${className}`} />;
}

/** 読み込み中（一覧の骨組み）。文字の「読み込み中…」の代わりに、これから出る形を先に見せる。 */
export function LoadingRows({ rows = 4, className = "h-16", label = "読み込み中" }: { rows?: number; className?: string; label?: string }) {
  return (
    <div role="status" aria-label={label} aria-busy="true" className="space-y-2" data-testid="loading-rows">
      {Array.from({ length: rows }, (_, i) => <Skeleton key={i} className={className} />)}
      <span className="sr-only">{label}…</span>
    </div>
  );
}

/** 読み込めなかったときの知らせ。やり直せるなら「もう一度試す」を出す。 */
export function ErrorNote({ children, onRetry, className = "" }: { children: ReactNode; onRetry?: () => void; className?: string }) {
  return (
    <div role="alert" className={`flex flex-wrap items-center gap-x-3 gap-y-2 rounded-2xl border border-red-500/40 bg-red-500/5 px-4 py-3 text-sm text-red-800 dark:text-red-300 ${className}`}>
      <span aria-hidden className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-red-500/15 text-xs font-bold">!</span>
      <span className="min-w-0 flex-1 break-words">{children}</span>
      {onRetry && <button type="button" onClick={onRetry} className="nh-press min-h-11 rounded-xl border border-red-500/40 px-4 text-xs font-semibold">もう一度試す</button>}
    </div>
  );
}

// ---- ページの見出し ----
/** どのページも同じ形の見出し（戻る・題・ひとことの説明・右の操作）。題の大きさ・太さをそろえる。 */
export function PageHeader({ title, lead, back, actions, children, titleTestId, level = 1 }: {
  title: ReactNode; lead?: ReactNode; back?: { to: string; label: string }; actions?: ReactNode; children?: ReactNode; titleTestId?: string;
  /** 2: PC の 2 列で、右に詳細（題は h1）が出ているときの一覧の見出し（1 つの画面に h1 を 2 つ置かない） */
  level?: 1 | 2;
}) {
  const H = level === 1 ? "h1" : "h2";
  return (
    <header className="nh-ph min-w-0">
      {back && <Link to={back.to} className="-ml-2 inline-flex min-h-11 items-center gap-1 rounded-xl px-2 text-xs font-medium text-accent-700 hover:bg-accent-600/10 dark:text-accent-300"><span aria-hidden>←</span>{back.label}</Link>}
      <div className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2">
        <H className={`min-w-0 flex-1 break-words font-bold leading-tight tracking-tight ${level === 1 ? "text-2xl" : "text-lg"}`} data-testid={titleTestId}>{title}</H>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {lead && <p className="mt-1.5 max-w-prose text-xs leading-relaxed text-zinc-500">{lead}</p>}
      {children}
    </header>
  );
}

// ---- 長い本文を折りたたむ ----
/** 中身が max（px）より高いときだけ、下をぼかして切り、「続きを読む」で開く（PC の「今週」のまとめ・今週の流れ。docs/design-pc-layout.md）。
 *  短い中身には何も足さない。高さは中の箱を測る（中身が後から届いても追う）。 */
export function Clamp({ max, children, testId, more = "続きを読む" }: { max: number; children: ReactNode; testId?: string; more?: string }) {
  const inner = useRef<HTMLDivElement>(null);
  const [over, setOver] = useState(false);
  const [open, setOpen] = useState(false);
  useLayoutEffect(() => {
    const el = inner.current;
    if (!el) return;
    const fit = () => setOver(el.offsetHeight > max + 40);      // 少しだけ長いものは切らない（切った分より「続きを読む」の方が場所を取る）
    fit();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [max]);
  const cut = over && !open;
  return (
    <div data-testid={testId} data-clamped={cut ? "true" : "false"}>
      <div style={cut ? { maxHeight: max, overflow: "hidden", WebkitMaskImage: "linear-gradient(#000 calc(100% - 56px), transparent)", maskImage: "linear-gradient(#000 calc(100% - 56px), transparent)" } : undefined}>
        <div ref={inner}>{children}</div>
      </div>
      {over && <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} data-testid="clamp-toggle"
        className="nh-press mt-1 inline-flex min-h-11 items-center gap-1 rounded-xl px-2 text-[13px] font-semibold text-accent-700 hover:bg-accent-600/10 dark:text-accent-300">{open ? "たたむ" : more}<span aria-hidden>{open ? "▴" : "▾"}</span></button>}
    </div>
  );
}

// ---- 選ぶボタンの並び（1 つだけ選ぶ） ----
/** radiogroup。分析・イベント・Things・テーマで別々に書いていたものを 1 つにした。押せる高さは 44px。
 *  rail は 1 行のまま横へ送る（絞り込みの段が狭い画面で何行にも折り返して、一覧が下へ押し出されるのを防ぐ）。 */
export function Segmented<T extends string | number>({ value, onChange, items, label, testId, className = "", stretch = false, rail = false }: {
  value: T; onChange: (v: T) => void; items: readonly (readonly [T, string])[]; label: string; testId?: string; className?: string; stretch?: boolean; rail?: boolean;
}) {
  return (
    <div role="radiogroup" aria-label={label} data-testid={testId} className={`flex gap-1.5 ${rail ? "nh-rail -m-1 overflow-x-auto p-1" : "flex-wrap"} ${className}`}>
      {items.map(([id, text]) => (
        <button key={String(id)} type="button" role="radio" aria-checked={value === id} onClick={() => onChange(id)}
          className={`nh-press nh-pick min-h-11 shrink-0 whitespace-nowrap rounded-full border px-3.5 text-xs transition-colors ${stretch ? "flex-1" : ""} ${value === id
            ? "border-accent-600 bg-accent-600 font-semibold text-white shadow-sm shadow-accent-600/30 dark:border-accent-500 dark:bg-accent-500"
            : "border-zinc-300 bg-white text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:border-zinc-500"}`}>{text}</button>
      ))}
    </div>
  );
}

// ---- 札（押すと別のページへ） ----
export const chip = "nh-press nh-chip inline-flex min-h-11 max-w-full items-center gap-1.5 rounded-full border border-zinc-300 bg-white px-3.5 text-xs font-medium hover:border-accent-600 hover:text-accent-700 dark:border-zinc-700 dark:bg-zinc-900 dark:hover:border-accent-400 dark:hover:text-accent-300";
export function ChipLink({ to, children, count, color, testId, title }: { to: string; children: ReactNode; count?: ReactNode; color?: string; testId?: string; title?: string }) {
  return (
    <Link to={to} data-testid={testId} title={title} className={chip}>
      {color && <span aria-hidden className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: color }} />}
      <span className="min-w-0 truncate">{children}</span>
      {count != null && <span className="num shrink-0 rounded-full bg-zinc-100 px-1.5 py-0.5 text-[10px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{count}</span>}
    </Link>
  );
}

// ---- Things の種類 ----
/** 種類の色は知識の地図の点と同じ（一覧・カード・地図で同じ色）。 */
export const typeColorVars = (type: EntityType) => ({ "--tc": ENTITY_TYPE_COLOR[type] ?? ENTITY_TYPE_COLOR.other, "--tcd": ENTITY_TYPE_COLOR_DARK[type] ?? ENTITY_TYPE_COLOR_DARK.other } as CSSProperties);
export function TypeBadge({ type }: { type: EntityType }) {
  return (
    <span style={typeColorVars(type)} className="inline-flex shrink-0 items-center gap-1 rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
      <span aria-hidden className="h-2 w-2 rounded-full bg-[var(--tc)] dark:bg-[var(--tcd)]" />{ENTITY_TYPE_LABEL[type] ?? type}
    </span>
  );
}

// ---- 数値の変化 ----
/** 増えた・減った・変わらないを、矢印と色で（色だけに頼らない）。増減に良し悪しの無い数値は neutral で色を付けない。 */
export function Delta({ value, text, neutral = false }: { value: number | null | undefined; text: string; neutral?: boolean }) {
  if (value == null || !text) return null;
  const up = value > 0, down = value < 0;
  const tone = neutral || (!up && !down) ? "bg-zinc-500/10 text-zinc-600 dark:text-zinc-300" : up ? "bg-emerald-500/12 text-emerald-700 dark:text-emerald-400" : "bg-red-500/12 text-red-700 dark:text-red-400";
  return <span data-testid="delta" data-dir={up ? "up" : down ? "down" : "flat"} className={`num inline-flex shrink-0 items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[11px] font-semibold ${tone}`}><span aria-hidden>{up ? "▲" : down ? "▼" : "＝"}</span>{text}</span>;
}

/** 割合の細い棒（0〜1）。 */
export function Meter({ ratio, className = "text-accent-600 dark:text-accent-400", label }: { ratio: number; className?: string; label?: string }) {
  const r = Math.max(0, Math.min(1, ratio || 0));
  return (
    <span role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true} className={`block h-1.5 w-full overflow-hidden rounded-full bg-zinc-500/15 ${className}`}>
      <span className="nh-grow block h-full rounded-full bg-current" style={{ width: `${Math.max(r * 100, r > 0 ? 4 : 0)}%` }} />
    </span>
  );
}

// ---- 空の状態 ----
/** 点と線のつながり（アプリのアイコンと同じ絵柄）。星がゆっくりまたたく。 */
function Constellation() {
  const pts: [number, number, number][] = [[18, 46, 3], [44, 20, 4.5], [70, 40, 3.5], [96, 16, 3], [102, 52, 4], [58, 62, 2.5]];
  const lines: [number, number][] = [[0, 1], [1, 2], [2, 3], [2, 4], [2, 5], [0, 5]];
  return (
    <svg viewBox="0 0 120 76" width="120" height="76" aria-hidden className="mx-auto text-accent-500 dark:text-accent-400">
      {lines.map(([a, b]) => <line key={`${a}-${b}`} x1={pts[a][0]} y1={pts[a][1]} x2={pts[b][0]} y2={pts[b][1]} stroke="currentColor" strokeOpacity="0.3" strokeWidth="1.2" strokeDasharray="2 3" />)}
      {pts.map(([x, y, r], i) => <circle key={i} className="nh-twinkle" cx={x} cy={y} r={r} fill={i === 1 ? "#f5c518" : "currentColor"} />)}
    </svg>
  );
}
/** まだ何も無いときの表示。何が起きると埋まるか・次に何をすればよいかを 1〜2 行で。 */
export function EmptyState({ title, hint, action, testId }: { title: ReactNode; hint?: ReactNode; action?: ReactNode; testId?: string }) {
  return (
    <div data-testid={testId} className="nh-empty rounded-3xl border border-dashed border-zinc-300 px-5 py-8 text-center dark:border-zinc-700">
      <Constellation />
      <p className="mt-3 text-sm font-semibold text-zinc-800 dark:text-zinc-100">{title}</p>
      {hint && <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-zinc-500">{hint}</p>}
      {action && <div className="mt-4 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  );
}

// ---- 一覧（行）----
/** 1 つの枠の中に ListRow を積む（カード 16・影なし・1px の線）。行の間の線は index.css の .nh-row が引く。 */
export function List({ children, className = "", testId }: { children: ReactNode; className?: string; testId?: string }) {
  return <div data-testid={testId} className={`nh-list overflow-hidden rounded-2xl border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900 ${className}`}>{children}</div>;
}
/** 一覧の 1 行（52px 以上）。左に絵（任意）・題・ひとこと・右に値・矢印。to なら Link（onClick は押したときの追加の処理）、onClick だけなら button、どちらも無ければ表示だけ。
 *  tone: alert＝失敗（赤い題）・caution＝注意（橙の題）。色だけに頼らないよう、意味は題の言葉で書く。
 *  action: 行の右に置く別のボタン（保存の星など）。入れ子の button にならないよう、行の本体の外（兄弟）に置く。
 *  bind: 本体に足す手の操作（長押しのメニューなど。useLongPress の結果）。 */
export function ListRow({ title, hint, lead, value, to, onClick, tone, chevron, testId, action, bind }: {
  title: ReactNode; hint?: ReactNode; lead?: ReactNode; value?: ReactNode; to?: string; onClick?: () => void; tone?: "alert" | "caution"; chevron?: boolean; testId?: string;
  action?: ReactNode; bind?: HTMLAttributes<HTMLElement>;
}) {
  const body = (
    <>
      {lead && <span aria-hidden className="grid h-8 w-8 shrink-0 place-items-center rounded-[9px] bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{lead}</span>}
      <span className="min-w-0 flex-1">
        <span className={`block break-words text-[15px] font-semibold leading-snug ${tone === "alert" ? "text-red-600 dark:text-red-400" : tone === "caution" ? "text-amber-700 dark:text-amber-400" : ""}`}>{title}</span>
        {hint && <span className="mt-0.5 block break-words text-xs leading-snug text-zinc-500">{hint}</span>}
      </span>
      {value != null && <span className="num flex shrink-0 items-center gap-1.5 whitespace-nowrap text-[13px] text-zinc-500">{value}</span>}
      {(chevron ?? Boolean(!action && (to || onClick))) && <span aria-hidden className="shrink-0 text-zinc-300 dark:text-zinc-600">›</span>}
    </>
  );
  const main = "flex min-h-[52px] w-full items-center gap-3 py-2.5 pl-4 pr-3.5 text-left";
  const press = "nh-press hover:bg-zinc-50 dark:hover:bg-zinc-800/60";
  const pick = (extra: string) => {
    if (to) return <Link to={to} onClick={onClick} {...(bind as object)} data-testid={action ? undefined : testId} className={`${main} ${press} ${extra}`}>{body}</Link>;
    if (onClick) return <button type="button" onClick={onClick} {...bind as object} data-testid={action ? undefined : testId} className={`${main} ${press} ${extra}`}>{body}</button>;
    return <div data-testid={action ? undefined : testId} className={`${main} ${extra}`}>{body}</div>;
  };
  if (action) return <div data-testid={testId} className="nh-row flex items-center">{pick("min-w-0 flex-1")}{action}</div>;
  return pick("nh-row");
}

// ---- 板（下から出る。PC は右の欄）----
const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), select, textarea, [tabindex]:not([tabindex='-1'])";
/** 開いている間だけ中身を描く。背景（scrim）・Esc・つまみを下へ引く・× で閉じる。md 以上は右の欄（幅 440px）。
 *  開いたら板の中へ focus を移し、閉じたら元の所へ戻す（キーボード・読み上げ）。Tab は板の中で回る。 */
export function Sheet({ open, onClose, title, children, footer, testId = "sheet", modal = true }: {
  open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; footer?: ReactNode; testId?: string;
  /** false: 背景で覆わず、後ろの画面（地図など）を操作できる。focus も奪わない（Esc・× で閉じる）。既定は true */
  modal?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const [drag, setDrag] = useState<number | null>(null);
  useEffect(() => {
    if (!open || !modal) return;
    const before = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    return () => before?.focus?.();
  }, [open, modal]);
  useEffect(() => { if (!open) setDrag(null); }, [open]);
  useEffect(() => {      // 背景で覆わない板は focus を奪わないので、Esc は画面全体で受ける
    if (!open || modal) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, modal, onClose]);
  if (!open) return null;
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") { e.stopPropagation(); onClose(); return; }
    if (e.key !== "Tab" || !ref.current) return;
    const els = [...ref.current.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.offsetParent !== null);
    if (!els.length) return;
    const first = els[0], last = els[els.length - 1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  const grab = {
    onPointerDown: (e: React.PointerEvent) => { (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); setDrag(0); },
    onPointerMove: (e: React.PointerEvent) => { if (drag !== null) setDrag(Math.max(0, drag + e.movementY)); },
    onPointerUp: () => { const far = (drag ?? 0) > 80; setDrag(null); if (far) onClose(); },
    onPointerCancel: () => setDrag(null),
  };
  return createPortal(
    <div className={`fixed inset-0 z-50 ${modal ? "" : "pointer-events-none"}`} data-testid={`${testId}-root`}>
      {modal && <div className="nh-scrim absolute inset-0 bg-scrim" onClick={onClose} data-testid={`${testId}-scrim`} />}
      <div ref={ref} role="dialog" aria-modal={modal} aria-labelledby={titleId} tabIndex={-1} onKeyDown={onKey} data-testid={testId}
        style={drag ? { transform: `translate3d(0, ${drag}px, 0)` } : undefined}
        className={`nh-sheet safe-bottom pointer-events-auto absolute inset-x-0 bottom-0 flex max-h-[88dvh] flex-col rounded-t-3xl bg-white shadow-float outline-none dark:bg-zinc-900 md:inset-y-0 md:left-auto md:right-0 md:max-h-none md:w-[440px] md:rounded-none md:rounded-l-3xl`}>
        <div className="grid h-[22px] shrink-0 touch-none place-items-center md:hidden" {...grab} aria-hidden><span className="h-[5px] w-[38px] rounded-full bg-zinc-300 dark:bg-zinc-700" /></div>
        <div className="flex shrink-0 items-center gap-2 px-5 pb-2 pt-1 md:pt-4">
          <h2 id={titleId} className="min-w-0 flex-1 break-words text-lg font-bold leading-tight">{title}</h2>
          <button type="button" onClick={onClose} aria-label="閉じる" data-testid={`${testId}-close`} className="nh-press -mr-2 grid min-h-11 min-w-11 place-items-center rounded-xl text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800">×</button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-4">{children}</div>
        {footer && <div className="flex shrink-0 gap-2 border-t border-zinc-200 px-4 pb-2 pt-2.5 dark:border-zinc-800">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

// ---- 「…」のメニュー ----
export interface MenuItem { id: string; label: string; onSelect?: () => void; to?: string; danger?: boolean; /** この項目の前に線を引く（危ない操作を分ける） */ divider?: boolean }
/** メニューの出す位置。rect＝「…」のボタンの下。point＝指（マウス）の位置の少し上（長押し・右クリック）。 */
export type MenuAnchor = { rect: DOMRect } | { x: number; y: number };

/** 出ているメニューの本体（角丸 16・行 44・影）。画面の端では内側へ寄せる。↑↓・Esc・外を押すと閉じる。
 *  「…」のボタン（Menu）と、長押し・右クリックで指の位置に出すメニューの両方がこれを使う。ignore の要素への pointerdown は「外」とみなさない（開閉のボタン）。
 *  危ない操作は danger で赤く、divider で線を挟んで分ける。 */
export function MenuPanel({ label, items, testId = "menu", anchor, onClose, ignore }: {
  label: string; items: MenuItem[]; testId?: string; anchor: MenuAnchor; onClose: (refocus: boolean) => void; ignore?: RefObject<HTMLElement | null>;
}) {
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  useLayoutEffect(() => {
    if (!box.current) return;
    const m = box.current.getBoundingClientRect();
    const maxLeft = window.innerWidth - m.width - 8, maxTop = window.innerHeight - m.height - 8;
    if ("rect" in anchor) {
      const r = anchor.rect;
      const below = r.bottom + 4;
      setPos({ left: Math.min(Math.max(8, r.right - m.width), maxLeft), top: below + m.height > window.innerHeight - 8 ? Math.max(8, r.top - m.height - 4) : below });
    } else {
      const above = anchor.y - 12 - m.height;      // 指の少し上。入らなければ下
      setPos({ left: Math.min(Math.max(8, anchor.x - m.width / 2), maxLeft), top: above >= 8 ? above : Math.max(8, Math.min(anchor.y + 12, maxTop)) });
    }
  }, [anchor, items.length]);
  useEffect(() => {
    const down = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node) && !ignore?.current?.contains(e.target as Node)) onClose(false); };
    document.addEventListener("pointerdown", down);
    return () => document.removeEventListener("pointerdown", down);
  }, [onClose, ignore]);
  const placed = pos !== null;
  useEffect(() => { if (placed) box.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus(); }, [placed]);      // 位置が決まってから（見えない間は focus できない）
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") { e.stopPropagation(); onClose(true); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const els = [...(box.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? [])];
    const i = els.indexOf(document.activeElement as HTMLElement);
    els[(i + (e.key === "ArrowDown" ? 1 : -1) + els.length) % els.length]?.focus();
  };
  const pick = (it: MenuItem) => { onClose(false); if (it.to) navigate(it.to); else it.onSelect?.(); };
  return createPortal(
    <div ref={box} role="menu" aria-label={label} data-testid={testId} onKeyDown={onKey}
      style={{ position: "fixed", top: pos?.top ?? 0, left: pos?.left ?? 0, visibility: pos ? "visible" : "hidden" }}
      className="nh-menu z-[55] min-w-52 max-w-[calc(100vw-16px)] rounded-2xl border border-zinc-200 bg-white p-1.5 shadow-float dark:border-zinc-800 dark:bg-zinc-900">
      {items.map((it) => (
        <div key={it.id}>
          {it.divider && <hr className="mx-1.5 my-1 border-0 border-t border-zinc-200 dark:border-zinc-800" />}
          <button type="button" role="menuitem" tabIndex={-1} onClick={() => pick(it)} data-testid={`${testId}-${it.id}`}
            className={`flex h-11 w-full items-center rounded-[10px] px-3 text-left text-[15px] hover:bg-zinc-100 dark:hover:bg-zinc-800 ${it.danger ? "text-red-600 dark:text-red-400" : ""}`}>{it.label}</button>
        </div>
      ))}
    </div>,
    document.body,
  );
}

/** 「…」のボタンと、その下に出るメニュー。 */
export function Menu({ label, items, testId = "menu", trigger, buttonClassName }: { label: string; items: MenuItem[]; testId?: string; trigger?: ReactNode; buttonClassName?: string }) {
  const [anchor, setAnchor] = useState<MenuAnchor | null>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const close = useCallback((refocus = true) => { setAnchor(null); if (refocus) btn.current?.focus(); }, []);
  return (
    <>
      <button ref={btn} type="button" aria-label={label} aria-haspopup="menu" aria-expanded={anchor !== null} data-testid={`${testId}-button`}
        onClick={() => setAnchor((a) => (a || !btn.current ? null : { rect: btn.current.getBoundingClientRect() }))}
        className={buttonClassName ?? "nh-press grid min-h-11 min-w-11 place-items-center rounded-xl text-lg leading-none text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"}>{trigger ?? "…"}</button>
      {anchor && <MenuPanel label={label} items={items} testId={testId} anchor={anchor} onClose={close} ignore={btn} />}
    </>
  );
}

// ---- 要対応の印と板 ----
export interface AttentionEntry { id: string; level: "error" | "warn" | "info"; title: string; hint?: string; to: string }
const LEVEL_WORD = { error: "失敗", warn: "確認", info: "お知らせ" } as const;
/** 上の行の右に置く「● 要対応 N」の札（高さ 32）。押すと板が出て、項目を押すとその画面へ行く。
 *  赤＝失敗・止まっている、橙＝承認待ち・もうすぐ上限、青＝知らせ。0 件なら何も出さない。青だけのときは「要対応」と言わず点だけにする。
 *  色だけに頼らず、板の中の各項目に「失敗・確認・お知らせ」の言葉を付ける。 */
export function Attention({ items, testId = "attention" }: { items: AttentionEntry[]; testId?: string }) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  const urgent = items.filter((i) => i.level !== "info").length;
  const top = items[0].level;
  const tone = top === "error" ? "bg-red-500/10 text-red-600 dark:bg-red-400/15 dark:text-red-400" : top === "warn" ? "bg-amber-500/12 text-amber-700 dark:bg-amber-400/15 dark:text-amber-400" : "bg-accent-600/10 text-accent-700 dark:text-accent-300";
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} data-testid={testId} data-level={top}
        aria-label={urgent ? `要対応 ${urgent} 件` : `お知らせ ${items.length} 件`}
        className={`nh-press inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full pl-2 pr-2.5 text-xs font-semibold ${tone}`}>
        <span aria-hidden className="h-2 w-2 rounded-full bg-current" />{urgent > 0 && <span>要対応 <span className="num">{urgent}</span></span>}
      </button>
      <Sheet open={open} onClose={() => setOpen(false)} title={urgent ? "要対応" : "お知らせ"} testId="attention-sheet">
        <AttentionRows items={items} onPick={() => setOpen(false)} />
      </Sheet>
    </>
  );
}

/** 要対応の項目の一覧（板の中と、設定のいちばん上で同じ形）。項目を押すとその画面へ行く。 */
export function AttentionRows({ items, onPick, itemTestId = "attention-item" }: { items: AttentionEntry[]; onPick?: () => void; itemTestId?: string }) {
  return (
    <List>
      {items.map((i) => (
        <ListRow key={i.id} to={i.to} onClick={onPick} testId={itemTestId} tone={i.level === "error" ? "alert" : i.level === "warn" ? "caution" : undefined}
          title={<><span className="mr-1.5 text-[11px] font-semibold">【{LEVEL_WORD[i.level]}】</span>{i.title}</>} hint={i.hint} />
      ))}
    </List>
  );
}
