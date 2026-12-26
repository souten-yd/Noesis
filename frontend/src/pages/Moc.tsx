import { Link, useParams } from "react-router-dom";
import { useMoc, useMocIndex } from "../api/things";
import { ChipLink, ErrorNote, LoadingRows, PageHeader, TypeBadge } from "../components/ui";
import { Card } from "../features/news/settingsUi";

/** 主題の入口（MOC。Map of Content）。/moc は入口の一覧（まとまりごと・チャンネルごと）、/moc/community/:id・/moc/channel/:id は 1 つの入口。
 *  主要な Things・最近の出来事・未解決の問いを並べる。まとまりは夜に関係から計算し、入口の中身は読むときに集める（自動生成）。 */
const day = (iso: string) => (iso ? new Date(iso).toLocaleDateString("ja-JP", { month: "numeric", day: "numeric" }) : "");

export function MocIndexPage() {
  const q = useMocIndex();
  return (
    <div className="nh-page nh-cols mx-auto min-w-0 max-w-3xl space-y-4 p-3 md:p-6" data-lead="side" data-testid="moc-index">
      <PageHeader back={{ to: "/entities", label: "Things の一覧" }} title="主題の入口" lead="調べ始める入口です。まとまりは関係（一緒に出る・型つき）から夜に自動で作ります。チャンネルは設定の検索テーマです。" />
      {q.isLoading && <LoadingRows rows={2} className="h-32" />}
      {q.isError && <ErrorNote onRetry={() => void q.refetch()}>入口を読み込めませんでした。</ErrorNote>}
      {q.data && (
        <>
          <Card id="moc-channels" title="チャンネルごと" hint="設定の検索テーマごとに、最近の記事に出た Things をまとめます。">
            <ul className="flex flex-wrap gap-2" data-testid="moc-channels">{q.data.channels.map((c) => (
              <li key={c.id} className="min-w-0 max-w-full"><ChipLink to={`/moc/channel/${c.id}`} testId="moc-channel" color={c.color}>{c.name}</ChipLink></li>
            ))}</ul>
          </Card>
          <Card id="moc-communities" title="まとまりごと" hint="関係で強くつながる Things の集まりです。名前は中心の Things と、そのまとまりらしい語です。">
            {q.data.communities.length === 0 ? <p className="text-xs text-zinc-500" data-testid="moc-no-communities">まだまとまりがありません（夜に計算します）。</p> : (
              <ul className="flex flex-wrap gap-2" data-testid="moc-communities">{q.data.communities.map((c) => (
                <li key={c.id} className="min-w-0 max-w-full"><ChipLink to={`/moc/community/${c.id}`} testId="moc-community" count={c.size}>{c.name}</ChipLink></li>
              ))}</ul>
            )}
          </Card>
        </>
      )}
    </div>
  );
}

export function MocPage() {
  const { kind = "", id = "" } = useParams();
  const q = useMoc(kind, id);
  if (q.isLoading) return <div className="mx-auto max-w-3xl p-3 md:p-6"><LoadingRows rows={3} className="h-28" /></div>;
  if (q.isError || !q.data) return <div className="mx-auto max-w-3xl p-3 md:p-6"><ErrorNote>その入口は見つかりません。<Link to="/moc" className="ml-2 font-semibold underline">入口の一覧へ</Link></ErrorNote></div>;
  const m = q.data;
  return (
    <div className="nh-page nh-cols mx-auto min-w-0 max-w-3xl space-y-4 p-3 md:p-6" data-testid="moc-page">
      <PageHeader back={{ to: "/moc", label: "主題の入口" }} title={m.title} titleTestId="moc-title"
        lead={<span className="num">{m.kind === "community" ? `${m.size} 件の Things のまとまり` : `最近 30 日の記事 ${m.size} 件`}</span>}>
        {m.kind === "community" && <p className="mt-2"><ChipLink to={`/map?community=${m.id}`} testId="moc-open-map">知識の地図で見る</ChipLink></p>}
      </PageHeader>
      <Card id="moc-things" title="主要な Things" hint="記事の多い順です。1 行の定義は AI が夜に作ります。">
        <ul className="nh-stagger space-y-1.5" data-testid="moc-things">{m.things.map((t) => (
          <li key={t.id}><Link to={`/entities/${t.id}`} className="nh-lift block min-h-11 rounded-2xl border border-zinc-200 px-3 py-2.5 hover:border-accent-600 dark:border-zinc-800">
            <span className="flex items-center gap-2"><span className="min-w-0 flex-1 truncate text-sm font-semibold">{t.name}</span>
              <TypeBadge type={t.type} />
              <span className="num shrink-0 text-xs text-zinc-500">{t.recent_articles ?? t.article_count} 件</span></span>
            {t.definition && <span className="mt-0.5 block text-[11px] leading-snug text-zinc-500">{t.definition}</span>}
          </Link></li>
        ))}</ul>
      </Card>
      <Card id="moc-events" title="最近の出来事">
        {m.events.length === 0 ? <p className="text-xs text-zinc-500" data-testid="moc-no-events">最近の出来事はありません。</p> : (
          <ul className="space-y-1.5" data-testid="moc-events">{m.events.map((e) => (
            <li key={e.id}><Link to={`/events/${e.id}`} className="nh-lift block min-h-11 rounded-2xl border border-zinc-200 px-3 py-2.5 text-sm hover:border-accent-600 dark:border-zinc-800"><span className="num mr-2 text-[11px] text-zinc-500">{day(e.last_at)}</span>{e.title}<span className="num ml-2 text-[11px] text-zinc-500">記事 {e.n_articles}</span></Link></li>
          ))}</ul>
        )}
      </Card>
      <Card id="moc-questions" title="未解決の問い" hint="この入口の Things のカードにある問いです。">
        {m.questions.length === 0 ? <p className="text-xs text-zinc-500" data-testid="moc-no-questions">まだありません。</p> : (
          <ul className="space-y-1.5" data-testid="moc-questions">{m.questions.map((x, i) => (
            <li key={i} className="border-l-2 border-amber-500/70 pl-3 text-sm"><Link to={`/entities/${x.entity_id}`} className="mr-2 text-[11px] font-semibold text-accent-700 underline dark:text-accent-300">{x.entity}</Link>{x.question}</li>
          ))}</ul>
        )}
      </Card>
    </div>
  );
}
