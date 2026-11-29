import type { CSSProperties, ReactNode } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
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
export function PageHeader({ title, lead, back, actions, children, titleTestId }: {
  title: ReactNode; lead?: ReactNode; back?: { to: string; label: string }; actions?: ReactNode; children?: ReactNode; titleTestId?: string;
}) {
  return (
    <header className="min-w-0">
      {back && <Link to={back.to} className="-ml-2 inline-flex min-h-11 items-center gap-1 rounded-xl px-2 text-xs font-medium text-accent-700 hover:bg-accent-600/10 dark:text-accent-300"><span aria-hidden>←</span>{back.label}</Link>}
      <div className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2">
        <h1 className="min-w-0 flex-1 break-words text-2xl font-bold leading-tight tracking-tight" data-testid={titleTestId}>{title}</h1>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {lead && <p className="mt-1.5 max-w-prose text-xs leading-relaxed text-zinc-500">{lead}</p>}
      {children}
    </header>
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
          className={`nh-press min-h-11 shrink-0 whitespace-nowrap rounded-full border px-3.5 text-xs transition-colors ${stretch ? "flex-1" : ""} ${value === id
            ? "border-accent-600 bg-accent-600 font-semibold text-white shadow-sm shadow-accent-600/30 dark:border-accent-500 dark:bg-accent-500"
            : "border-zinc-300 bg-white text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:border-zinc-500"}`}>{text}</button>
      ))}
    </div>
  );
}

// ---- 札（押すと別のページへ） ----
export const chip = "nh-press inline-flex min-h-11 max-w-full items-center gap-1.5 rounded-full border border-zinc-300 bg-white px-3.5 text-xs font-medium hover:border-accent-600 hover:text-accent-700 dark:border-zinc-700 dark:bg-zinc-900 dark:hover:border-accent-400 dark:hover:text-accent-300";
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
    <div data-testid={testId} className="rounded-3xl border border-dashed border-zinc-300 px-5 py-8 text-center dark:border-zinc-700">
      <Constellation />
      <p className="mt-3 text-sm font-semibold text-zinc-800 dark:text-zinc-100">{title}</p>
      {hint && <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-zinc-500">{hint}</p>}
      {action && <div className="mt-4 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  );
}
