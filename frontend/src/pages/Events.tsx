import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { SPLIT, SplitView } from "../layouts/SplitView";
import { useMediaQuery } from "../layouts/useShellHooks";
import { hoursSince, sinceLabel, useEvent, useEvents, type EventRow, type EventSort } from "../api/events";
import { ENTITY_TYPE_LABEL } from "../api/news";
import { ChipLink, EmptyState, ErrorNote, LoadingRows, PageHeader, Segmented } from "../components/ui";
import { EventsOverview } from "../features/knowledge/Overviews";
import { Card } from "../features/news/settingsUi";

/** イベント（/events）: 同じ出来事を報じる記事のまとまり（SimHash・題の語・取り出したThingsの重なりで、言語をまたいで粗くまとめる）。
 *  イベントのページ（/events/:id）は関わる記事を時刻順に・出どころの種類ごとに。要約は AI（無料の LLM）で、記事が 3 件以上・出どころ 2 以上のときだけ。 */
const SORTS: [EventSort, string][] = [["recent", "動きの新しい順"], ["size", "記事の多い順"], ["first", "初報の新しい順"]];
const DAYS: [number, string][] = [[1, "1 日"], [2, "2 日"], [7, "7 日"], [30, "30 日"]];
const AI_SUMMARY = "AI の要約";
const time = (iso: string) => new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });

export function PrimaryMark() {
  return <span data-testid="primary-mark" className="inline-flex items-center gap-1 rounded-full bg-emerald-600/15 px-2 py-0.5 text-[11px] font-semibold text-emerald-800 dark:text-emerald-300"><span aria-hidden>✓</span>一次情報あり</span>;
}

/** 一覧の 1 枚。左に「記事の数」を大きく、出どころの数は点の並びで（多いほど広く報じられている）。6 時間以内に動いたものは点が灯る。 */
function Row({ e }: { e: EventRow }) {
  const live = hoursSince(e.last_at) < 6;
  const cur = useParams().id === String(e.id);      // PC の 2 列で、右に出している 1 件
  return (
    <li data-cur={cur || undefined} className={`nh-lift nh-item min-w-0 rounded-2xl border bg-white p-3 dark:bg-zinc-900 ${cur ? "border-accent-600 ring-1 ring-accent-600 dark:border-accent-400 dark:ring-accent-400" : "border-zinc-200 dark:border-zinc-800"}`} data-testid="event-row">
      <div className="flex min-w-0 gap-3">
        <div className="num grid h-14 w-14 shrink-0 place-content-center rounded-2xl bg-accent-600/10 text-center text-accent-700 dark:text-accent-300" data-testid="event-count">
          <span className="text-xl font-bold leading-none"><span className="sr-only">記事 </span>{e.n_articles}<span className="sr-only"> 件</span></span><span aria-hidden className="mt-0.5 text-[10px] leading-none">記事</span>
        </div>
        <div className="min-w-0 flex-1">
          <Link to={`/events/${e.id}`} className="block min-w-0 hover:underline" data-testid="event-link" data-kb-row aria-current={cur ? "page" : undefined}><h2 className="break-words text-[15px] font-semibold leading-snug">{e.title}</h2></Link>
          <p className="num mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-zinc-500">
            <span className="inline-flex items-center gap-1" title="出どころの数">
              <span aria-hidden className="inline-flex gap-0.5">{Array.from({ length: Math.min(e.n_sources, 6) }, (_, i) => <i key={i} className="h-1.5 w-1.5 rounded-full bg-accent-500" />)}</span>出どころ {e.n_sources}
            </span>
            {e.has_primary && <PrimaryMark />}
            <span title={time(e.first_at)} className="inline-flex items-center gap-1">{live && <span className="nh-live text-emerald-500" title="6 時間以内に新しい記事" />}初報 {sinceLabel(hoursSince(e.first_at))}</span>
          </p>
        </div>
      </div>
      {e.summary && <p className="mt-2 break-words rounded-xl bg-amber-500/5 px-3 py-2 text-xs leading-relaxed text-zinc-700 dark:text-zinc-300" data-testid="event-summary"><span className="mr-1 font-semibold text-amber-700 dark:text-amber-400">{AI_SUMMARY}</span>{e.summary}</p>}
      {e.entities.length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-1.5" aria-label="Things" data-testid="event-entities">
          {e.entities.map((t) => <li key={t.id} className="min-w-0 max-w-full"><ChipLink to={`/entities/${t.id}`} title={ENTITY_TYPE_LABEL[t.type] ?? t.type}>{t.name}</ChipLink></li>)}
        </ul>
      )}
    </li>
  );
}

/** 携帯・狭い PC: 一覧のページと 1 件のページを行き来する。PC（1280px 以上）: 左に一覧・右に 1 件（SplitView）。一覧の絞り込みは 1 件を開いても残る。 */
export default function EventsPage() {
  const split = useMediaQuery(SPLIT);
  const { id } = useParams();
  if (!split) return id ? <EventPage /> : <EventsList />;
  return <SplitView label="出来事の一覧" list={<EventsList pane level={id ? 2 : 1} />} detail={id ? <EventPage /> : null} overview={<EventsOverview />} emptyTitle="出来事を選んでください" emptyHint="左の一覧から選ぶと、関わる記事の年表がここに出ます。j / k キーで前後へ移れます。" />;
}

function EventsList({ pane = false, level = 1 }: { pane?: boolean; level?: 1 | 2 }) {
  const [sort, setSort] = useState<EventSort>("recent");
  const [days, setDays] = useState(2);
  const [primary, setPrimary] = useState(false);
  const q = useEvents({ sort, days, primary });
  return (
    <div className={pane ? "space-y-3 p-4" : "nh-page mx-auto max-w-3xl space-y-4 p-3 md:p-6"} data-testid="events-page">
      <PageHeader level={level} title="出来事" lead={pane && level === 2 ? undefined : "同じ出来事を報じる記事のまとまりです（言語をまたいで、題の近さ・取り出したThingsの重なりで粗くまとめます。別の出来事が混ざることも、同じ出来事が分かれることもあります）。"} />
      <div className="nh-filters flex flex-col gap-2 rounded-3xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-zinc-900">
        <Segmented label="期間" value={days} onChange={setDays} items={DAYS} testId="event-days" rail />
        <Segmented label="並び" value={sort} onChange={setSort} items={SORTS} testId="event-sort" rail />
        <label className="flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" className="h-5 w-5" checked={primary} onChange={(e) => setPrimary(e.target.checked)} data-testid="event-primary" />一次情報（公式の発表）があるものだけ</label>
      </div>
      {q.isLoading && <LoadingRows rows={4} className="h-28" />}
      {q.isError && <ErrorNote onRetry={() => void q.refetch()}>イベントを読み込めませんでした。</ErrorNote>}
      {q.data && q.data.items.length === 0 && (
        <EmptyState testId="events-empty" title="この条件のイベントはまだありません" hint="期間を広げるか、「一次情報があるものだけ」を外すと見つかるかもしれません。同じ出来事の記事が 2 つ以上そろうと、ここに並びます。" />
      )}
      {q.data && q.data.items.length > 0 && (
        <section aria-label="イベントの一覧" className="space-y-2">
          <p className="num text-xs text-zinc-500" data-testid="events-total">{q.data.total} 件</p>
          <ul className="nh-stagger space-y-2">{q.data.items.map((e) => <Row key={e.id} e={e} />)}</ul>
        </section>
      )}
    </div>
  );
}

export function EventPage() {
  const id = Number(useParams().id);
  const q = useEvent(id);
  const [origin, setOrigin] = useState("");
  const split = useMediaQuery(SPLIT);
  if (q.isLoading) return <div className="mx-auto max-w-3xl p-3 md:p-6"><LoadingRows rows={4} className="h-24" /></div>;
  if (q.isError || !q.data) return <div className="mx-auto max-w-3xl p-3 md:p-6"><ErrorNote>そのイベントは見つかりません。<Link to="/events" className="ml-2 font-semibold underline">イベントの一覧へ</Link></ErrorNote></div>;
  const d = q.data;
  const shown = d.articles.filter((a) => !origin || a.origin === origin);
  const origins: [string, string][] = [["", `すべて ${d.n_articles}`], ...d.origins.map((o) => [o.origin, `${o.label} ${o.n}`] as [string, string])];
  return (
    <div className="nh-page nh-detail pc-cols mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid="event-page">
      <PageHeader back={split ? undefined : { to: "/events", label: "イベントの一覧" }} title={d.title} titleTestId="event-title">
        <p className="num mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-zinc-500">
          <span className="rounded-full bg-accent-600/10 px-2 py-0.5 font-semibold text-accent-700 dark:text-accent-300">記事 {d.n_articles} 件</span><span>出どころ {d.n_sources}</span>{d.has_primary && <PrimaryMark />}
          <span data-testid="event-since">初報 {sinceLabel(d.hours_since_first)}（{time(d.first_at)}）</span>
        </p>
      </PageHeader>
      {d.summary && (
        <Card id="event-summary-card" title={AI_SUMMARY} hint="記事の題と概要だけを根拠に、AI（無料の LLM）が 1 回だけ書きました。間違いを含むことがあります。">
          <p className="break-words text-sm leading-relaxed" data-testid="event-summary">{d.summary}</p>
          {d.summary_model && <p className="mt-1 text-[11px] text-zinc-500">{d.summary_model}</p>}
        </Card>
      )}
      {d.entities.length > 0 && (
        <ul className="flex flex-wrap gap-2" aria-label="Things" data-testid="event-entities">
          {d.entities.map((t) => <li key={t.id} className="min-w-0 max-w-full"><ChipLink to={`/entities/${t.id}`} count={t.n}>{t.name}</ChipLink></li>)}
        </ul>
      )}
      <Card id="event-articles" title="関わる記事" hint="公開の時刻順です。出どころの種類で絞れます。">
        <Segmented label="出どころの種類" value={origin} onChange={setOrigin} items={origins} testId="event-origins" />
        <ol className="relative ml-1.5 space-y-3 border-l-2 border-accent-600/25" data-testid="event-timeline">
          {shown.map((a) => (
            <li key={a.id} className="relative min-w-0 pl-4" data-testid="event-article">
              <span aria-hidden className={`absolute -left-[7px] top-1 h-3 w-3 rounded-full border-2 border-white dark:border-zinc-900 ${a.origin === "official" ? "bg-emerald-500" : "bg-accent-500"}`} />
              <p className="num flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-zinc-500">
                <span>{time(a.published_at)}</span><span>{a.source}</span>
                <span className={`rounded-full px-2 py-0.5 font-medium ${a.origin === "official" ? "bg-emerald-600/15 text-emerald-800 dark:text-emerald-300" : "bg-zinc-100 dark:bg-zinc-800"}`}>{a.origin_label}</span>
                {a.is_rep && <span className="font-semibold text-accent-700 dark:text-accent-300">代表</span>}
              </p>
              <p className="break-words text-sm font-medium">{a.url ? <a href={a.url} target="_blank" rel="noopener noreferrer" className="hover:underline">{a.title}</a> : a.title}</p>
              {a.summary && <p className="line-clamp-2 break-words text-xs text-zinc-500">{a.summary}</p>}
            </li>
          ))}
        </ol>
      </Card>
    </div>
  );
}
