import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { SPLIT, SplitView } from "../layouts/SplitView";
import { useMediaQuery } from "../layouts/useShellHooks";
import { useDebounced } from "../lib/useDebounced";
import { ENTITY_TYPE_LABEL, relativeTime, useEntities, useEntity, type EntityDetail, type EntityRow, type EntityType } from "../api/news";
import { hoursSince } from "../api/events";
import { mergeStage, useMergeAction, useMergeCandidates } from "../api/things";
import { ChipLink, EmptyState, ErrorNote, LoadingRows, Meter, PageHeader, Segmented, TypeBadge, typeColorVars } from "../components/ui";
import { EntitiesOverview } from "../features/knowledge/Overviews";
import KnowledgeCard from "../features/knowledge/KnowledgeCard";
import { Card, field } from "../features/news/settingsUi";

/** Things（/entities）: 要素の取り出し（AI。無料 LLM）で記事から取れた、モデル・ソフト・組織などの一覧。名前の検索・種類・期間で絞る。
 *  Thingsのページ（/entities/:id）は記事の年表・facts・一緒に出るThings。facts は「AI の取り出し」の印つき（確かめた事実ではない）。 */
const AI_MARK = "AI の取り出し";
const DAY_CHOICES: [number, string][] = [[0, "全期間"], [1, "1 日"], [7, "7 日"], [30, "30 日"]];
const SORTS = [["count", "記事の多い順"], ["recent", "最近出た順"]] as const;
const FACT_KIND: Record<string, string> = { release: "公開", benchmark: "性能", price: "価格", date: "日付", claim: "主張", other: "その他" };

const day = (iso: string) => (iso ? new Date(iso).toLocaleDateString("ja-JP", { year: "numeric", month: "numeric", day: "numeric" }) : "—");

/** 一覧の 1 枚。左の線と点は種類の色（知識の地図と同じ）。数は大きく、棒は一覧の中での多さ。24 時間以内に出たものには点が灯る。 */
function Row({ e, days, max }: { e: EntityRow; days: number; max: number }) {
  const fresh = hoursSince(e.last_seen) < 24;
  const n = days ? e.period_count : e.article_count;
  const cur = useParams().id === String(e.id);      // PC の 2 列で、右に出している 1 件
  return (
    <li className="min-w-0">
      <Link to={`/entities/${e.id}`} data-testid="entity-row" style={typeColorVars(e.type)} data-kb-row aria-current={cur ? "page" : undefined}
        className={`nh-lift nh-item relative flex h-full min-h-[4.5rem] min-w-0 items-center gap-3 overflow-hidden rounded-2xl border bg-white py-2.5 pl-4 pr-3 hover:border-accent-600 dark:bg-zinc-900 dark:hover:border-accent-400 ${cur ? "border-accent-600 ring-1 ring-accent-600 dark:border-accent-400 dark:ring-accent-400" : "border-zinc-200 dark:border-zinc-800"}`}>
        <span aria-hidden className="absolute inset-y-0 left-0 w-1 bg-[var(--tc)] dark:bg-[var(--tcd)]" />
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 break-words text-sm font-semibold leading-snug">{e.name}</span>
          <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-zinc-500">
            <TypeBadge type={e.type} />
            <span className="inline-flex items-center gap-1">{fresh && <span data-testid="entity-fresh" title="24 時間以内に記事に出ました" className="nh-live text-emerald-500" />}{relativeTime(e.last_seen)}</span>
          </span>
          <span className="mt-1.5 block"><Meter ratio={n / max} className="text-[var(--tc)] dark:text-[var(--tcd)]" /></span>
        </span>
        <span className="num shrink-0 text-right leading-none" title="記事の数">
          <span className="block text-xl font-bold">{n}</span>
          <span className="mt-1 block text-[10px] text-zinc-500">{days ? `/ ${e.article_count} 件` : "件"}</span>
        </span>
      </Link>
    </li>
  );
}

function MergePanel() {
  const q = useMergeCandidates();
  const act = useMergeAction();
  if (!q.data || (q.data.total === 0 && q.data.merges.length === 0)) return null;
  const recent = q.data.merges.filter((m) => !m.undone).slice(0, 8);
  return (
    <Card id="merge-candidates" title="最近自動で寄せたもの" hint="同じ物の別の表記（Inc.・版の書き方・日本語と英語の表記）は、夜に自動で 1 つにまとめます。まず規則、次に Wikidata（同じ項目なら同じ物）、最後に AI が確かさつきで判断します。間違っていたら「戻す」で元に分けます（戻した組は二度と寄せません）。">
      {recent.length === 0 ? <p className="text-xs text-zinc-500" data-testid="merge-empty">まだ自動で寄せたものはありません。</p> : (
        <ul className="space-y-1.5 text-xs" data-testid="merge-history">
          {recent.map((m) => (
            <li key={m.id} data-testid="merge-row" className="flex flex-wrap items-center gap-2 rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-800">
              <span className="min-w-0 flex-1"><span className="font-semibold">{m.loser.name}</span> → <span className="font-semibold">{m.winner.name}</span>
                <span className="ml-2 text-zinc-500">{mergeStage(m)}</span></span>
              {m.can_undo && <button type="button" data-testid="merge-undo" disabled={act.isPending} onClick={() => act.mutate({ path: `/merges/${m.id}/undo` })} className="nh-press min-h-11 rounded-full border border-zinc-300 px-4 font-semibold dark:border-zinc-700">戻す</button>}
            </li>
          ))}
        </ul>
      )}
      {q.data.total > 0 && <p className="mt-2 text-xs text-zinc-500" data-testid="merge-pending">判断待ちの組が {q.data.total} 件あります。夜に Wikidata と AI が自動で調べます。</p>}
    </Card>
  );
}

/** 携帯・狭い PC: 一覧のページと 1 件のページを行き来する。PC（1280px 以上）: 左に一覧・右に 1 件（SplitView）。一覧の絞り込みは 1 件を開いても残る。 */
export default function EntitiesPage() {
  const split = useMediaQuery(SPLIT);
  const { id } = useParams();
  if (!split) return id ? <EntityPage /> : <EntitiesList />;
  return <SplitView label="物の一覧" list={<EntitiesList pane level={id ? 2 : 1} />} detail={id ? <EntityPage /> : null} overview={<EntitiesOverview />} emptyTitle="物を選んでください" emptyHint="左の一覧から選ぶと、概要・関係・記事の年表がここに出ます。j / k キーで前後へ移れます。" />;
}

function EntitiesList({ pane = false, level = 1 }: { pane?: boolean; level?: 1 | 2 }) {
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const [days, setDays] = useState(0);
  const [sort, setSort] = useState<"count" | "recent">("count");
  const dq = useDebounced(q);      // 打っている間は間引き、次の結果が届くまで前の一覧を残す
  const list = useEntities({ q: dq, type, days, sort }, true);
  const items = list.data?.items ?? [];
  const max = Math.max(1, ...items.map((e) => (days ? e.period_count : e.article_count)));
  const filtered = Boolean(q.trim() || type || days);
  return (
    <div className={pane ? "space-y-3 p-4" : "nh-page mx-auto max-w-4xl space-y-4 p-3 md:p-6"} data-testid="entities-page">
      <PageHeader level={level} title="物" lead={pane && level === 2 ? undefined : <>記事から AI（無料の LLM）が取り出した、モデル・ソフト・組織などの一覧です。{AI_MARK}なので、間違いを含みます。</>}>
        <p className="mt-3 flex flex-wrap gap-2">
          <ChipLink to="/moc" testId="things-moc-link">主題の入口</ChipLink>
          <ChipLink to="/map" testId="things-map-link">知識の地図</ChipLink>
        </p>
      </PageHeader>
      <div className="nh-filters space-y-2 rounded-3xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-zinc-900">
        <div className="grid gap-2 sm:grid-cols-3">
          <input type="search" aria-label="Thingsを探す" placeholder="名前で探す" value={q} onChange={(e) => setQ(e.target.value)} className={`${field} h-11 sm:col-span-2`} />
          <select aria-label="種類" value={type} onChange={(e) => setType(e.target.value)} className={`${field} h-11`}>
            <option value="">すべての種類</option>
            {(Object.keys(ENTITY_TYPE_LABEL) as EntityType[]).map((t) => <option key={t} value={t}>{ENTITY_TYPE_LABEL[t]}</option>)}
          </select>
        </div>
        <Segmented label="期間" value={days} onChange={setDays} items={DAY_CHOICES} testId="entity-days" rail />
        <Segmented label="並び" value={sort} onChange={setSort} items={SORTS} rail />
      </div>
      {list.isLoading && <LoadingRows rows={6} className="h-[4.5rem]" />}
      {list.isError && <ErrorNote onRetry={() => void list.refetch()}>Thingsを読み込めませんでした。</ErrorNote>}
      {list.data && items.length === 0 && (
        <EmptyState testId="entities-empty" title={filtered ? "この条件に合うThingsはありません" : "まだThingsがありません"}
          hint={filtered ? "名前・種類・期間をゆるめると見つかるかもしれません。" : "OpenRouter の鍵を入れると、新しい記事から順に取り出します。"}
          action={filtered ? <button type="button" onClick={() => { setQ(""); setType(""); setDays(0); }} className="nh-press min-h-11 rounded-full border border-zinc-300 px-4 text-xs font-semibold dark:border-zinc-700">条件をすべて外す</button>
            : <Link to="/settings" className="nh-press inline-flex min-h-11 items-center rounded-full bg-accent-600 px-4 text-xs font-semibold text-white">設定を開く</Link>} />
      )}
      {list.data && items.length > 0 && (
        <section aria-label="Things の一覧" className="space-y-2">
          <p className="num text-xs text-zinc-500" data-testid="entities-total">{list.data.total} 件{days ? `（大きい数は直近 ${days} 日の記事）` : ""}</p>
          <ul className={`nh-stagger grid gap-2 ${pane ? "" : "sm:grid-cols-2"}`}>{items.map((e) => <Row key={e.id} e={e} days={days} max={max} />)}</ul>
        </section>
      )}
      <MergePanel />
    </div>
  );
}

export function EntityPage() {
  const id = Number(useParams().id);
  const q = useEntity(id);
  const split = useMediaQuery(SPLIT);
  if (q.isLoading) return <div className="mx-auto max-w-3xl p-3 md:p-6"><LoadingRows rows={4} className="h-24" /></div>;
  if (q.isError || !q.data) return <div className="mx-auto max-w-3xl p-3 md:p-6"><ErrorNote>そのThingsは見つかりません。<Link to="/entities" className="ml-2 font-semibold underline">Thingsの一覧へ</Link></ErrorNote></div>;
  const d = q.data;
  return <EntityView d={d} id={id} split={split} />;
}

/** 物から物へたどった道のり（この画面を開いている間だけ覚える・6 個まで）。PC の 1 件の題の上に、どこから来たかを出す。 */
const trail: { id: number; name: string }[] = [];
function useTrail(id: number, name: string) {
  useEffect(() => {
    const at = trail.findIndex((t) => t.id === id);
    if (at >= 0) trail.splice(at);      // 戻ったときは、そこから先を捨てる
    trail.push({ id, name });
    if (trail.length > 6) trail.shift();
  }, [id, name]);
  const at = trail.findIndex((t) => t.id === id);
  return at >= 0 ? trail.slice(0, at) : trail.slice(-5);
}

function EntityView({ d, id, split }: { d: EntityDetail; id: number; split: boolean }) {
  const came = useTrail(id, d.name);
  return (
    <div className="nh-page nh-detail pc-cols mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid="entity-page">
      {came.length > 0 && (
        <nav className="nh-trail nh-pc-only" aria-label="たどった道のり" data-span data-testid="entity-trail" key={id}>
          {came.map((t) => <Link key={t.id} to={`/entities/${t.id}`}>{t.name}</Link>)}<b aria-current="page">{d.name}</b>
        </nav>
      )}
      <PageHeader back={split ? undefined : { to: "/entities", label: "Thingsの一覧" }} title={d.name} titleTestId="entity-name">
        <p className="mt-2 flex flex-wrap items-center gap-2 text-xs text-zinc-500">
          <TypeBadge type={d.type} />{hoursSince(d.last_seen) < 24 && <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400"><span className="nh-live" />24 時間以内に動き</span>}
        </p>
        <dl className="num mt-3 grid grid-cols-3 gap-2 text-center">
          {([["記事", `${d.article_count} 件`], ["初出", day(d.first_seen)], ["最後", day(d.last_seen)]] as const).map(([k, v]) => (
            <div key={k} className="min-w-0 rounded-2xl border border-zinc-200 bg-white px-1 py-2 dark:border-zinc-800 dark:bg-zinc-900"><dt className="text-[10px] text-zinc-500">{k}</dt><dd className="mt-0.5 break-words text-sm font-bold">{v}</dd></div>
          ))}
        </dl>
        {d.aliases.length > 0 && <p className="mt-2 text-xs text-zinc-500">別の表記: {d.aliases.join("、")}</p>}
      </PageHeader>

      <KnowledgeCard id={id} />

      <Card id="entity-facts" title={`facts（${AI_MARK}）`} hint="記事の題・抜粋に書かれていることだけを AI が取り出したものです。確かめた事実ではないので、元の記事で確かめてください。">
        {d.facts.length === 0 ? <p className="text-xs text-zinc-500" data-testid="entity-no-facts">取り出した fact はありません。</p> : (
          <ul className="space-y-2" data-testid="entity-facts">
            {d.facts.map((f) => (
              <li key={f.id} className="rounded-2xl border border-zinc-200 p-3 text-sm dark:border-zinc-700">
                <p className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full bg-accent-600/10 px-2 py-0.5 text-[11px] font-semibold text-accent-700 dark:text-accent-300">{FACT_KIND[f.kind] ?? f.kind}</span>
                  {f.value && <span className="num rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-bold dark:bg-zinc-800">{f.value}</span>}
                  <span className="min-w-0 break-words">{f.text}</span>
                </p>
                <p className="mt-1 text-[11px] text-zinc-500">
                  {f.ai_extracted && <span data-testid="ai-mark" className="mr-1 font-semibold text-amber-700 dark:text-amber-400">{AI_MARK}</span>}
                  {f.model} · {day(f.published_at)} · {f.article_title}
                </p>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card id="entity-timeline" title="記事の年表" hint="このThingsが出た記事を、新しい順に並べます。">
        <ol className="relative ml-1.5 space-y-3 border-l-2 border-accent-600/25" data-testid="entity-timeline">
          {d.timeline.map((a) => (
            <li key={a.id} className="relative pl-4">
              <span aria-hidden className="absolute -left-[7px] top-1 h-3 w-3 rounded-full border-2 border-white bg-accent-500 dark:border-zinc-900" />
              <p className="num text-[11px] text-zinc-500">{day(a.published_at)} · {a.source}</p>
              <p className="break-words text-sm font-medium">{a.url ? <a href={a.url} target="_blank" rel="noopener noreferrer" className="hover:underline">{a.title}</a> : a.title}</p>
              {a.summary && <p className="line-clamp-2 text-xs text-zinc-500">{a.summary}</p>}
            </li>
          ))}
        </ol>
      </Card>

      {d.related.length > 0 && (
        <Card id="entity-related" title="一緒に出るThings" hint="同じ記事に出た回数の多い順です。">
          <ul className="flex flex-wrap gap-2" data-testid="entity-related">
            {d.related.map((r) => <li key={r.id} className="min-w-0 max-w-full"><ChipLink to={`/entities/${r.id}`} count={r.count}>{r.name}</ChipLink></li>)}
          </ul>
        </Card>
      )}
    </div>
  );
}
