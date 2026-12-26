/** 記事の板と、一覧の 1 行（docs/UI-REDESIGN.md 3.2・ui-mock/read.html）。
 *  行を押すと板が開く（iPhone は下から・PC は右の欄。部品は components/ui.tsx の Sheet）。板は要点と本文の訳（押したとき）・同じ出来事・物まで。
 *  全文はアプリの中では読ませず、「元の記事を開く」で元のページ（新しいタブ）へ行く（利用者の決定 2026-12-01 7 章 3）。
 *  行の「保存」以外の操作（もっと見たい・興味なし・既読・リンクを写す・隠す）は「…」のメニュー（板の下の行・行の長押し／右クリック）へ集めた。 */
import { useEffect, useState, type CSSProperties } from "react";
import { Link, useLocation } from "react-router-dom";
import { create } from "zustand";
import { ENTITY_TYPE_LABEL, relativeTime, useNewsAction, type NewsAction, type NewsItem, type NewsState } from "../../api/news";
import { ListRow, Menu, MenuPanel, Sheet, type MenuAnchor, type MenuItem } from "../../components/ui";
import { useLongPress } from "../../components/useLongPress";
import { useToasts } from "../../stores";
import { ArticleLink } from "./ArticleLink";
import { BodyMark, TranslatedMark, shownTitle } from "./TranslatedMark";

export interface ArticleField { id: string; name: string; color: string }

// ---- どの記事の板を開いているか（画面に 1 つ）----
interface ArticleView { item: NewsItem | null; open: (item: NewsItem) => void; close: () => void; patch: (id: number, state: NewsState) => void }
export const useArticleView = create<ArticleView>((set) => ({
  item: null,
  open: (item) => set({ item }),
  close: () => set({ item: null }),
  patch: (id, state) => set((s) => (s.item?.id === id ? { item: { ...s.item, state } } : s)),
}));

/** 1 件の操作（保存・もっと見たい・隠す…）とメニューの項目。行の長押しと板の「…」で同じものを使う。 */
function useArticleOps(item: NewsItem, afterHide?: () => void) {
  const act = useNewsAction();
  const toast = useToasts((s) => s.show);
  const patch = useArticleView((s) => s.patch);
  const send = (action: NewsAction, on = true) => act.mutate({ id: item.id, action, on }, { onSuccess: ({ state }) => patch(item.id, state) });
  const toggle = (action: NewsAction) => send(action, !item.state[action]);
  const hide = () => {
    if (item.state.hide) { send("hide", false); return; }
    send("hide", true);
    toast("隠しました", "info", { label: "元に戻す", onClick: () => send("hide", false) });      // 取り消せる操作は確認を出さず、知らせに「元に戻す」
    afterHide?.();
  };
  const copy = async () => {
    try { await navigator.clipboard.writeText(item.url ?? ""); toast("リンクを写しました", "success"); }
    catch { toast("リンクを写せませんでした", "error"); }
  };
  const s = item.state;
  const items: MenuItem[] = [
    { id: "star", label: s.star ? "保存を外す" : "保存", onSelect: () => toggle("star") },
    { id: "like", label: s.like ? "「もっと見たい」を外す" : "もっと見たい", onSelect: () => toggle("like") },
    { id: "dislike", label: s.dislike ? "「興味なし」を外す" : "興味なし", onSelect: () => toggle("dislike") },
    ...(s.open ? [] : [{ id: "read", label: "既読にする", onSelect: () => send("open") }]),
    ...(item.url ? [{ id: "copy", label: "リンクを写す", onSelect: copy }] : []),
    { id: "hide", label: s.hide ? "隠すのをやめる" : "隠す", danger: !s.hide, divider: true, onSelect: hide },
  ];
  return { toggle, send, items };
}

function StarButton({ item, onToggle, className = "" }: { item: NewsItem; onToggle: () => void; className?: string }) {
  return (
    <button type="button" aria-pressed={item.state.star} aria-label={item.state.star ? "保存を外す" : "保存"} title="保存" data-testid="article-star" onClick={onToggle}
      className={`nh-press grid min-h-11 min-w-11 shrink-0 place-items-center rounded-xl text-lg hover:bg-zinc-100 dark:hover:bg-zinc-800 ${item.state.star ? "text-amber-600 dark:text-amber-400" : "text-zinc-500"} ${className}`}>
      {item.state.star ? "★" : "☆"}
    </button>
  );
}

const kickerDot = (color?: string): CSSProperties => ({ backgroundColor: color ?? "currentColor" });

/** 一覧の 1 行（ListRow の形）。押すと板・長押し／右クリックでメニュー。残すのは分野の点・出どころ・時刻・題・（広い画面では）要約 2 行・保存だけ。 */
/** 記事の小さな絵（PC の「今週」の新着）。読めなかった絵は出さない。元のサイトへ referrer は送らない（NewsCard と同じ）。 */
function Thumb({ url }: { url: string }) {
  const [broken, setBroken] = useState(false);
  if (broken) return null;
  return <img src={url} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" onError={() => setBroken(true)} className="nh-thumb" />;
}

export function ArticleRow({ item, field, dimRead = false, testId = "article-row", thumb = false }: { item: NewsItem; field?: ArticleField; dimRead?: boolean; testId?: string; /** 絵があれば右に小さく出す */ thumb?: boolean }) {
  const open = useArticleView((s) => s.open);
  const ops = useArticleOps(item);
  const [at, setAt] = useState<MenuAnchor | null>(null);
  const press = useLongPress((p) => setAt(p));
  const read = dimRead && item.state.open;
  return (
    <>
      <ListRow testId={testId} bind={press} onClick={() => open(item)} chevron={false}
        title={<span className={`line-clamp-2 ${read ? "font-medium text-zinc-500 dark:text-zinc-400" : ""}`}>{shownTitle(item)}</span>}
        hint={<>
          <span className="flex min-w-0 items-center gap-1.5"><span aria-hidden className="h-2 w-2 shrink-0 rounded-full" style={kickerDot(field?.color)} />
            <span className="truncate">{field && <>{field.name} · </>}{item.source} · {relativeTime(item.published_at)}</span></span>
          {item.summary && <span className="mt-0.5 hidden md:line-clamp-2">{item.summary}</span>}
        </>}
        value={thumb && item.image_url ? <Thumb url={item.image_url} /> : undefined}
        action={<StarButton item={item} onToggle={() => ops.toggle("star")} className="mr-1" />} />
      {at && <MenuPanel label="記事の操作" items={ops.items} testId="article-menu" anchor={at} onClose={() => setAt(null)} />}
    </>
  );
}

/** 板。ニュースの画面に 1 つだけ置く（行は useArticleView().open で開く）。 */
export function ArticleSheetHost({ fields, onTopic }: { fields: ArticleField[]; onTopic: (topic: string) => void }) {
  const item = useArticleView((s) => s.item);
  const close = useArticleView((s) => s.close);
  const loc = useLocation();
  useEffect(() => { close(); }, [loc.pathname, close]);      // 物・出来事のページへ移るとき、戻ってきて勝手に開かないよう閉じる
  useEffect(() => close, [close]);
  if (!item) return null;
  return <ArticleSheet item={item} field={fields.find((f) => f.id === item.channel)} onClose={close} onTopic={onTopic} />;
}

function ArticleSheet({ item, field, onClose, onTopic }: { item: NewsItem; field?: ArticleField; onClose: () => void; onTopic: (topic: string) => void }) {
  const ops = useArticleOps(item, onClose);
  const send = ops.send;
  const heading = "mb-1.5 mt-5 text-xs font-semibold text-zinc-500";
  return (
    <Sheet open onClose={onClose} title={shownTitle(item)} testId="article-sheet"
      footer={<>
        {item.url
          ? <ArticleLink item={item} onOpen={() => send("open")} className="nh-press flex min-h-11 min-w-0 flex-1 items-center justify-center gap-1.5 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white hover:bg-accent-700 dark:bg-accent-500 dark:hover:bg-accent-400"
              label="元の記事を開く（新しいタブ）" testId="article-open">元の記事を開く <span aria-hidden>↗</span></ArticleLink>
          : <span className="flex min-h-11 flex-1 items-center justify-center text-xs text-zinc-500">元の記事へのリンクがありません</span>}
        <StarButton item={item} onToggle={() => ops.toggle("star")} className="border border-zinc-300 dark:border-zinc-700" />
        <Menu label="その他" items={ops.items} testId="article-menu" buttonClassName="nh-press grid min-h-11 min-w-11 place-items-center rounded-xl border border-zinc-300 text-lg leading-none text-zinc-600 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800" />
      </>}>
      <div className="nw" data-design="week">
        <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-zinc-500">
          <span aria-hidden className="h-2 w-2 shrink-0 rounded-full" style={kickerDot(field?.color)} />
          {field && <span>{field.name} ·</span>}<span>{item.source}</span><span>· {relativeTime(item.published_at)}</span><BodyMark item={item} />
        </p>
        <TranslatedMark item={item} />
        {item.summary && <><h3 className={heading}>要点</h3><p className="text-[15px] leading-relaxed" data-testid="article-summary">{item.summary}</p></>}
        {!!item.event && item.event.others > 0 && (
          <><h3 className={heading}>同じ出来事</h3>
            <Link to={`/events/${item.event.id}`} data-testid="news-event" title={`同じ出来事を報じる記事のまとまり（出どころ ${item.event.sources}）`}
              className="nh-press flex min-h-11 items-center rounded-xl border border-zinc-200 px-3 text-sm font-semibold text-accent-700 dark:border-zinc-800 dark:text-accent-300">
              ほか {item.event.others} 件{item.event.primary ? "（一次情報あり）" : ""}<span aria-hidden className="ml-auto text-zinc-300 dark:text-zinc-600">›</span></Link></>
        )}
        {!!item.also && !item.event && <p className="mt-4 text-xs text-zinc-500" title={(item.also_sources ?? []).join("、")} data-testid="news-also">ほか {item.also} か所が報道しています{item.also_sources?.length ? `（${item.also_sources.join("、")}）` : ""}</p>}
        {!!item.entities?.length && (
          <><h3 className={heading}>関係する物</h3>
            <ul className="card-ents" aria-label="物（AI の取り出し）" data-testid="card-entities">
              {item.entities.map((e) => <li key={e.id}><Link to={`/entities/${e.id}`} title={`${ENTITY_TYPE_LABEL[e.type] ?? e.type}（AI の取り出し）`}>{e.name}</Link></li>)}
            </ul></>
        )}
        {item.topics.length > 0 && (
          <><h3 className={heading}>話題</h3>
            <ul className="card-chips" aria-label="話題">
              {item.topics.slice(0, 4).map((topic) => <li key={topic}><button type="button" onClick={() => { onClose(); onTopic(topic); }}>{topic}</button></li>)}
            </ul></>
        )}
      </div>
    </Sheet>
  );
}
