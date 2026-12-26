import { useState } from "react";
import { Link } from "react-router-dom";
import { useEntities } from "../api/news";
import { useDebounced } from "../lib/useDebounced";
import { COND_LABEL, useWatch, useWatchActions, useWatchChanges, type WatchChange } from "../api/watch";
import { Delta, EmptyState, ErrorNote, List, ListRow, LoadingRows, PageHeader, TypeBadge } from "../components/ui";
import { Card, field, ghost, primary } from "../features/news/settingsUi";

/** 見張り（/watch。動きの 1 つ目）: 見張る物を足し、「前回見てから何が変わったか」を機械的な要約で見る。LLM は使わない。
 *  「見た」を押すまで起点は進まない（要約を読むだけでは変わらない）。LLM には API（GET /watch/changes?format=text）で同じ要約が渡る。 */
const day = (iso: string) => iso.slice(0, 10);

function Section({ title, children, testId }: { title: string; children: React.ReactNode; testId: string }) {
  return <div data-testid={testId} className="mt-3"><h4 className="flex items-center gap-2 text-[11px] font-semibold text-zinc-500">{title}<span aria-hidden className="h-px flex-1 bg-zinc-200 dark:bg-zinc-800" /></h4><ul className="mt-1.5 space-y-1.5 text-xs leading-relaxed">{children}</ul></div>;
}

function Change({ c }: { c: WatchChange }) {
  return (
    <li className={`min-w-0 rounded-2xl border bg-white p-3 dark:bg-zinc-900 ${c.quiet ? "border-zinc-200 dark:border-zinc-800" : "border-accent-600/40"}`} data-testid="watch-change">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link to={`/entities/${c.thing.id}`} className="inline-flex min-h-11 min-w-0 items-center gap-2 break-words text-[15px] font-semibold hover:underline">{!c.quiet && <span className="nh-live text-accent-500" />}{c.thing.name}</Link>
        <span className="num text-[11px] text-zinc-500">{day(c.since)} 以降</span>
      </div>
      {c.quiet && <p className="text-xs text-zinc-500" data-testid="watch-quiet">変化はありません。</p>}
      {c.change_points.length > 0 && (
        <Section title="変化点" testId="watch-points">{c.change_points.map((p, i) => <li key={i} className="break-words rounded-xl bg-amber-500/10 px-3 py-2 font-medium text-amber-900 dark:text-amber-200">{p.line}</li>)}</Section>
      )}
      {c.claims.length > 0 && (
        <Section title="新しい主張（AI の取り出し）" testId="watch-claims">
          {c.claims.map((x) => (
            <li key={x.id} className="break-words">
              {x.grounded && <span title="原文に照合できた" className="mr-1 text-emerald-700 dark:text-emerald-400">◎</span>}{x.text}
              {x.value && <span className="num ml-1 font-semibold">{x.value}</span>}
              {x.cond && <span className="ml-1 text-zinc-500">（{Object.entries(x.cond).map(([k, v]) => `${COND_LABEL[k] ?? k} ${v}`).join("・")}）</span>}
              {x.src && <span className="ml-1 text-[11px] text-zinc-400">{x.src}</span>}
            </li>
          ))}
        </Section>
      )}
      {c.metrics.length > 0 && (
        <Section title="数値の変化" testId="watch-metrics">
          {c.metrics.map((m, i) => (
            <li key={i} className="num flex flex-wrap items-center gap-x-2 gap-y-1 break-words"><span>{m.metric}{m.cond ? `（${m.cond}）` : ""}: <span className="text-sm font-bold">{m.value}{m.unit}</span></span>{m.previous !== undefined && <span className="text-zinc-500">（前 {m.previous}{m.pct != null ? `・${m.pct > 0 ? "+" : ""}${m.pct}%` : ""}）</span>}{m.pct != null && <Delta value={m.pct} text={`${Math.abs(m.pct)}%`} />}</li>
          ))}
        </Section>
      )}
      {c.relations.length > 0 && <Section title="新しい関係" testId="watch-relations">{c.relations.map((r) => <li key={r.id} className="break-words">{r.subject} → {r.object}<span className="ml-1 text-zinc-500">（{r.type}）</span></li>)}</Section>}
      {c.versions.length > 0 && <Section title="版・リリース" testId="watch-versions">{c.versions.map((v) => <li key={v.doc} className="break-words">{v.title}{v.version && <span className="num ml-1 font-semibold">{v.version}</span>}<span className="ml-1 text-zinc-500">{day(v.at)}</span></li>)}</Section>}
      {c.events.length > 0 && <Section title="出来事" testId="watch-events">{c.events.map((e) => <li key={e.id}><Link to={`/events/${e.id}`} className="break-words hover:underline">{e.title}</Link><span className="ml-1 text-zinc-500">記事 {e.n_articles}</span></li>)}</Section>}
    </li>
  );
}

export default function WatchPage() {
  const watch = useWatch();
  const changes = useWatchChanges();
  const act = useWatchActions();
  const [q, setQ] = useState("");
  const dq = useDebounced(q);      // 打っている間は間引き、空のあいだは呼ばない
  const found = useEntities({ q: dq, type: "", days: 0, sort: "count" }, true, dq.trim() !== "");
  const watched = new Set((watch.data?.items ?? []).map((w) => w.entity.id));
  return (
    <div className="nh-page nh-watch mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid="watch-page">
      <PageHeader title="見張り" lead="見張る物を足すと、前に見てから新しくなった主張・数値・関係・版・出来事・変化点を集めます（AI の解説は付けません。主張は AI の取り出しです）。「見た」を押すと、そこから先の差になります。" />
      <Card id="watch-add" title="見張る物を足す">
        <label className="block text-xs text-zinc-500" htmlFor="watch-q">物の名前</label>
        <input id="watch-q" type="search" className={`${field} h-11 w-full`} value={q} onChange={(e) => setQ(e.target.value)} placeholder="例: llama.cpp" data-testid="watch-search" />
        {q.trim() && (
          <ul className="nh-stagger space-y-1" data-testid="watch-found">
            {(found.data?.items ?? []).slice(0, 6).map((e) => (
              <li key={e.id} className="flex min-w-0 items-center justify-between gap-2 text-sm">
                <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 break-words">{e.name}<TypeBadge type={e.type} /></span>
                <button type="button" className={`${ghost} nh-press min-h-11 shrink-0 rounded-full px-4`} disabled={watched.has(e.id) || act.add.isPending} onClick={() => act.add.mutate(e.id)} data-testid="watch-add-btn">{watched.has(e.id) ? "監視中" : "足す"}</button>
              </li>
            ))}
            {found.data && found.data.items.length === 0 && <li className="text-xs text-zinc-500">見つかりません。</li>}
          </ul>
        )}
      </Card>
      {watch.isLoading && <LoadingRows rows={2} />}
      {watch.isError && <ErrorNote onRetry={() => void watch.refetch()}>見張る物の一覧を読み込めませんでした。</ErrorNote>}
      {watch.data && watch.data.items.length === 0 && <EmptyState testId="watch-empty" title="見張っている物はまだありません" hint="上で足してください。気になるモデル・ソフト・会社を足しておくと、次に開いたときに「前回から何が変わったか」だけをまとめて見られます。" />}
      {watch.data && watch.data.items.length > 0 && (
        <section aria-labelledby="watch-list-h" className="space-y-1.5" id="watch-list">
          <h2 id="watch-list-h" className="px-1 text-xs font-semibold text-zinc-500">見張っている物（{watch.data.items.length}）</h2>
          <List testId="watch-list">
            {watch.data.items.map((w) => (
              <ListRow key={w.id} testId="watch-row" to={`/entities/${w.entity.id}`} title={w.entity.name} hint={`前回 ${day(w.seen_at)}`}
                action={<button type="button" className={`${ghost} nh-press mr-2 min-h-11 shrink-0 rounded-full px-4`} onClick={() => act.remove.mutate(w.entity.id)} aria-label={`${w.entity.name} を外す`}>外す</button>} />
            ))}
          </List>
        </section>
      )}
      {changes.data && changes.data.items.length > 0 && (
        <section aria-labelledby="watch-changes-h" className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="watch-changes-h" className="text-sm font-semibold text-zinc-500">前回から（変化のある物 <span data-testid="watch-changed" className="num text-base font-bold text-zinc-900 dark:text-zinc-100">{changes.data.changed}</span> / {changes.data.items.length}）</h2>
            <button type="button" className={`${primary} nh-press min-h-11 rounded-full`} onClick={() => act.seen.mutate(null)} disabled={act.seen.isPending} data-testid="watch-seen">見た（ここから先の差にする）</button>
          </div>
          <ul className="nh-stagger space-y-2">{changes.data.items.map((c) => <Change key={c.thing.id} c={c} />)}</ul>
        </section>
      )}
    </div>
  );
}
