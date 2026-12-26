/** 探す（/find）。記事・物・資料をまとめて探し、種類ごと（find-group-*）に少しずつ並べる（docs/UI-REDESIGN.md 3.3・ui-mock/find.html）。
 *  入力欄は殻（layouts/FindBox.tsx。携帯は下の入力欄・PC は上の検索欄）にあり、語は URL の ?q= に載る。この画面は q を読んで結果を出すだけ。
 *  使う既存の API: 記事＝GET /news/items?q=（アーカイブ全体）・物＝GET /entities?q=・資料＝POST /knowledge/search。新しい API は作らない。
 *  出来事は backend に語の条件が無いので出さない。
 *  「たずねる」は AONEXIS の AI アシスタントへ渡す（二重に作らない）。つないだ AONEXIS が画面の URL を知らせているときだけ札を出し、押すと新しいタブで <URL>/assistant?ask=<問い> を開く（自動では送らない）。 */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ENTITY_TYPE_LABEL, useEntities, useNewsChannels, useNewsItems, useNewsPrefs, DEFAULT_PREFS, type EntityRow, type NewsItem } from "../api/news";
import { useAskTarget } from "../api/link";
import { useKnowledgeSearch, useShards, type KnowledgeHit } from "../api/knowledge";
import { ArticleRow, ArticleSheetHost } from "../features/news/ArticleSheet";
import { EmptyState, ErrorNote, List, ListRow, LoadingRows, PageHeader, Segmented } from "../components/ui";
import { FindDesk, rememberRecent } from "../features/find/FindDesk";
import { useMediaQuery } from "../layouts/useShellHooks";
import "../styles/news.css";

type Kind = "all" | "articles" | "things" | "docs";
const KINDS: readonly (readonly [Kind, string])[] = [["all", "すべて"], ["articles", "記事"], ["things", "物"], ["docs", "資料"]];
const SHOW = { articles: 5, things: 12, docs: 5 };      // 「すべて」のとき種類ごとに出す数。1 つの種類を選ぶと全部（読み込んだ分）
/** 広い PC（1360px〜）は縦が余るので、読み込んだ分の中から多めに出す（問い合わせは増やさない）。 */
const SHOW_WIDE = { articles: 12, things: 30, docs: 8 };
const useShow = () => (useMediaQuery("(min-width: 1360px)") ? SHOW_WIDE : SHOW);

/** 種類ごとのまとまり。stale＝いま見えているのは前の語の結果（次の結果を待っている）。薄くして残し、届いたら入れ替える（骨組みに戻して揺らさない）。 */
function Group({ id, title, count, children, more, stale = false }: { id: string; title: string; count?: string; children: React.ReactNode; more?: React.ReactNode; stale?: boolean }) {
  return (
    <section data-testid={`find-group-${id}`} data-stale={stale || undefined} aria-busy={stale || undefined} aria-labelledby={`fg-${id}`} className={`nh-find-group mt-6 min-w-0 transition-opacity duration-150 motion-reduce:transition-none ${stale ? "opacity-55" : ""}`}>
      <div className="mb-2 flex items-baseline gap-2"><h2 id={`fg-${id}`} className="text-lg font-bold">{title}</h2>{count && <span className="num text-xs text-zinc-500">{count}</span>}{stale && <span aria-hidden className="nh-live text-accent-500" />}</div>
      {children}
      {more && <div className="mt-2">{more}</div>}
    </section>
  );
}
const moreBtn = "nh-press flex min-h-11 w-full items-center justify-center rounded-xl border border-zinc-300 px-4 text-[13px] font-semibold text-accent-700 dark:border-zinc-700 dark:text-accent-300";

function Articles({ q, all, onPick }: { q: string; all: boolean; onPick: (kind: Kind) => void }) {
  const prefs = useNewsPrefs().data ?? DEFAULT_PREFS;
  const channels = useNewsChannels().data?.channels ?? [];
  const items = useNewsItems({ view: "latest", kinds: "", q, date: "", topic: "", source: "", channel: "" }, true, 0, true);
  const list: NewsItem[] = useMemo(() => items.data?.pages.flatMap((p) => p.items) ?? [], [items.data]);
  const fields = channels.map((c) => ({ id: c.id, name: c.name, color: c.color }));
  const SHOW = useShow();
  const shown = all ? list.slice(0, SHOW.articles) : list;
  const hasMore = items.hasNextPage || shown.length < list.length;
  return (
    <Group id="articles" title="記事" stale={items.isPlaceholderData} count={items.isSuccess ? `${list.length}${items.hasNextPage ? " 件以上" : " 件"}` : undefined}
      more={hasMore && (all
        ? <button type="button" className={moreBtn} onClick={() => onPick("articles")}>記事をすべて見る</button>
        : <button type="button" className={moreBtn} disabled={items.isFetchingNextPage || !items.hasNextPage} onClick={() => items.fetchNextPage()}>{items.isFetchingNextPage ? "読み込み中" : "もっと見る"}</button>)}>
      {items.isLoading ? <LoadingRows rows={3} /> : items.isError ? <ErrorNote onRetry={() => void items.refetch()}>記事を探せませんでした。</ErrorNote>
        : list.length === 0 ? <p className="rounded-2xl border border-dashed border-zinc-300 px-4 py-5 text-center text-sm text-zinc-500 dark:border-zinc-700">この語の記事は見つかりませんでした。</p>
        : <List testId="find-articles">{shown.map((item) => <ArticleRow key={item.id} item={item} field={fields.find((f) => f.id === item.channel)} dimRead={prefs.taste.dim_read} thumb={prefs.display.images} />)}</List>}
    </Group>
  );
}

function ThingChip({ e }: { e: EntityRow }) {
  return (
    <Link to={`/entities/${e.id}`} data-testid="find-thing" className="nh-press inline-flex min-h-11 max-w-full items-center gap-2 rounded-full border border-zinc-300 bg-white px-3.5 text-[13px] hover:border-accent-600 dark:border-zinc-700 dark:bg-zinc-900">
      <span className="min-w-0 truncate font-semibold">{e.name}</span>
      <span className="shrink-0 text-[11px] text-zinc-500">{ENTITY_TYPE_LABEL[e.type] ?? e.type}</span>
      <span className="num shrink-0 text-[11px] text-zinc-500">記事 {e.article_count}</span>
    </Link>
  );
}

function Things({ q, all, onPick }: { q: string; all: boolean; onPick: (kind: Kind) => void }) {
  const found = useEntities({ q, type: "", days: 0, sort: "count" }, true);
  const rows = found.data?.items ?? [];
  const SHOW = useShow();
  const shown = all ? rows.slice(0, SHOW.things) : rows;
  return (
    <Group id="things" title="物" stale={found.isPlaceholderData} count={found.isSuccess ? `${found.data.total} 件` : undefined}
      more={found.isSuccess && (all && rows.length > shown.length
        ? <button type="button" className={moreBtn} onClick={() => onPick("things")}>物をすべて見る（{found.data.total} 件）</button>
        : <Link to={`/entities`} className={moreBtn}>物の一覧へ</Link>)}>
      {found.isLoading ? <LoadingRows rows={1} className="h-11" /> : found.isError ? <ErrorNote onRetry={() => void found.refetch()}>物を探せませんでした。</ErrorNote>
        : rows.length === 0 ? <p className="rounded-2xl border border-dashed border-zinc-300 px-4 py-5 text-center text-sm text-zinc-500 dark:border-zinc-700">この語の物は見つかりませんでした。</p>
        : <div className="flex flex-wrap gap-1.5">{shown.map((e) => <ThingChip key={e.id} e={e} />)}</div>}
    </Group>
  );
}

function Docs({ q, all, onPick }: { q: string; all: boolean; onPick: (kind: Kind) => void }) {
  const SHOW = useShow();
  const found = useKnowledgeSearch(q, all ? SHOW.docs + 1 : 30);
  const shards = useShards(false).data?.shards ?? [];
  const label = (id: string) => shards.find((s) => s.id === id);
  const hits: KnowledgeHit[] = found.data?.hits ?? [];
  const shown = all ? hits.slice(0, SHOW.docs) : hits;
  return (
    <Group id="docs" title="資料" stale={found.isPlaceholderData} more={all && hits.length > shown.length && <button type="button" className={moreBtn} onClick={() => onPick("docs")}>資料をすべて見る</button>}>
      {found.isLoading ? <LoadingRows rows={2} /> : found.isError ? <ErrorNote onRetry={() => void found.refetch()}>資料を探せませんでした。</ErrorNote>
        : hits.length === 0 ? <p className="rounded-2xl border border-dashed border-zinc-300 px-4 py-5 text-center text-sm text-zinc-500 dark:border-zinc-700">この語の資料は見つかりませんでした。</p>
        : <List testId="find-docs">{shown.map((h) => {
          const sh = label(h.shard);
          const vault = sh?.vault === true;
          const hint = <>{sh?.label ?? h.shard}{h.doc.source && <> · {h.doc.source}</>}{vault && <> · ローカルだけ</>}{h.snippet && <span className="mt-0.5 block line-clamp-2">{h.snippet}</span>}</>;
          return <ListRow key={`${h.shard}-${h.doc.id}`} testId="find-doc" title={h.doc.title || h.doc.ident} hint={hint}
            value={vault ? <span role="img" aria-label="守る資料（ローカルだけ）" title="守る資料（ローカルだけ）" className="text-zinc-500"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><rect x="5" y="11" width="14" height="9" rx="2" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></svg></span> : undefined}
            to={undefined} onClick={h.doc.url ? () => window.open(h.doc.url, "_blank", "noopener,noreferrer") : undefined} chevron={Boolean(h.doc.url)} />;
        })}</List>}
    </Group>
  );
}

export default function FindPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const q = (params.get("q") ?? "").trim().slice(0, 100);
  const [kind, setKind] = useState<Kind>("all");
  const channels = useNewsChannels().data?.channels ?? [];
  const all = kind === "all";
  const askUrl = useAskTarget().data?.url ?? "";
  const askQ = (params.get("q") ?? "").trim().slice(0, 500);
  const wide = useMediaQuery("(min-width: 1024px)");
  useEffect(() => {      // 2 秒とどまった語を「最近探した語」に覚える（打っている途中の語は覚えない）
    if (q === "") return;
    const t = setTimeout(() => rememberRecent(q), 2000);
    return () => clearTimeout(t);
  }, [q]);
  const desk = wide && q === "";      // PC で語がまだ無い: 探す前の机
  return (
    <div data-testid="find-page" data-desk={desk || undefined} className={`nh-find mx-auto px-4 pb-8 pt-3 max-[359px]:px-3 md:px-7 md:pt-6 ${q !== "" && all ? "max-w-3xl lg:max-w-[1400px]" : "max-w-3xl"}`}>
      <PageHeader title="探す" lead={desk ? undefined : "記事・物・資料を、アーカイブ全体からまとめて探します。"} />
      {/* 探し方の切り替えは、たずねる先（AONEXIS）があるときだけ出す。1 つしか無い切り替えは置かない */}
      {askUrl !== "" && (
        <div data-testid="find-mode" role="group" aria-label="探し方" className="mt-3 flex gap-1.5">
          <span aria-current="true" className="grid min-h-11 place-items-center rounded-full bg-zinc-900 px-4 text-[13px] font-semibold text-white dark:bg-zinc-100 dark:text-zinc-900">探す</span>
          {askQ === ""
            ? <span data-testid="find-ask" aria-disabled="true" className="grid min-h-11 place-items-center rounded-full border border-zinc-300 px-4 text-[13px] text-zinc-500 dark:border-zinc-700">たずねる</span>
            : <a data-testid="find-ask" href={`${askUrl}/assistant?ask=${encodeURIComponent(askQ)}`} target="_blank" rel="noopener noreferrer" title="AONEXIS の AI アシスタントで、この問いを開きます"
                className="nh-press grid min-h-11 place-items-center rounded-full border border-zinc-300 px-4 text-[13px] font-semibold text-accent-700 dark:border-zinc-700 dark:text-accent-300">たずねる</a>}
        </div>
      )}
      {desk ? <FindDesk /> : q === "" ? (
        <div className="mt-6"><EmptyState testId="find-empty" title="探す語を入れてください" hint="入力欄に語を入れると、記事・物・資料をまとめて探します。" /></div>
      ) : (
        <>
          <p className="nh-find-q mt-4 text-sm text-zinc-600 dark:text-zinc-400" data-testid="find-title"><b>「{q}」</b>の検索結果</p>
          <div className="mt-2"><Segmented value={kind} onChange={setKind} items={KINDS} label="種類" testId="find-kind" rail /></div>
          {/* PC（1024px 以上）の「すべて」: 左に記事（主）・右に物と資料。1 つの種類を選ぶと読みやすい幅の 1 列 */}
          <div data-testid="find-results" className={all ? "lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(320px,2fr)] lg:items-start lg:gap-x-10 xl:grid-cols-[minmax(0,3fr)_minmax(360px,2fr)]" : ""}>
            {(all || kind === "articles") && <Articles q={q} all={all} onPick={setKind} />}
            <div className="min-w-0">
              {(all || kind === "things") && <Things q={q} all={all} onPick={setKind} />}
              {(all || kind === "docs") && <Docs q={q} all={all} onPick={setKind} />}
            </div>
          </div>
          <ArticleSheetHost fields={channels.map((c) => ({ id: c.id, name: c.name, color: c.color }))} onTopic={(t) => navigate(`/find?q=${encodeURIComponent(t)}`)} />
        </>
      )}
    </div>
  );
}
