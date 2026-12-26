/** PC の 2 列（一覧＋詳細）で、まだ 1 件を選んでいないときに右へ出す「まとめ」（docs/design-lux-desktop.md 4.2。右を「選んでください」だけで空けない）。
 *  物: 書庫にある数・この 7 日に勢いのある物・上位の種類ごとの内訳。出来事: この 2 日でいちばん大きな出来事を大きく、続く出来事を並べる。
 *  読むのは今ある API だけ: 物＝左の一覧と同じ問い合わせ（共有）＋ GET /entities?days=7&sort=count の 1 回、出来事＝ GET /events?sort=size&days=2 の 1 回。
 *  どちらも探すの机（features/find/FindDesk.tsx）と同じ問い合わせなので、先にそちらを開いていれば読み直さない。 */
import { Link } from "react-router-dom";
import { hoursSince, sinceLabel, useEvents } from "../../api/events";
import { ENTITY_TYPE_COLOR, ENTITY_TYPE_COLOR_DARK, ENTITY_TYPE_LABEL, useEntities, type EntityType } from "../../api/news";
import { TypeBadge } from "../../components/ui";

const Keys = () => <p className="nh-ov-keys">左の一覧から選ぶと、ここに 1 件が開きます。<kbd className="lx-kbd">j</kbd> <kbd className="lx-kbd">k</kbd> で前後へ。</p>;

export function EntitiesOverview() {
  const all = useEntities({ q: "", type: "", days: 0, sort: "count" }, true);
  const week = useEntities({ q: "", type: "", days: 7, sort: "count" });
  const top = all.data?.items ?? [];
  const byType = new Map<EntityType, number>();
  for (const e of top) byType.set(e.type, (byType.get(e.type) ?? 0) + 1);
  const types = [...byType.entries()].sort((a, b) => b[1] - a[1]);
  const moved = top.filter((e) => hoursSince(e.last_seen) < 24).length;
  const hot = week.data?.items.slice(0, 12) ?? [];
  return (
    <div className="nh-ov lx-enter" data-testid="split-empty">
      <p className="lx-eyebrow">物のまとめ</p>
      <p className="nh-ov-t">記事から取り出した、モデル・ソフト・組織・人。</p>
      <div className="nh-ov-stats">
        <div className="lx-stat" data-size="lg"><span className="k">書庫にある物</span><span className="v num">{all.data ? all.data.total.toLocaleString("ja-JP") : "—"}<small>件</small></span></div>
        <div className="lx-stat"><span className="k">この 7 日に記事に出た物</span><span className="v num">{week.data ? week.data.total.toLocaleString("ja-JP") : "—"}<small>件</small></span></div>
        <div className="lx-stat"><span className="k">上位 {top.length} のうち 24 時間以内に動いた物</span><span className="v num">{all.data ? moved : "—"}<small>件</small></span></div>
      </div>
      <div className="nh-ov-cols">
        <section className="lx-section" aria-labelledby="ov-hot">
          <div className="lx-section-h"><h2 id="ov-hot">この 7 日に勢いのある物</h2></div>
          {hot.length === 0 ? <p className="nh-desk-none">{week.isLoading ? "読み込み中…" : "この 7 日に記事に出た物はまだありません。"}</p> : (
            <ol className="nh-hot" data-cols="thing">{hot.map((e, i) => (
              <li key={e.id}><Link to={`/entities/${e.id}`}><span className="n num" aria-hidden>{i + 1}</span><span className="t">{e.name}</span><TypeBadge type={e.type} /><span className="g num">{e.period_count} 件</span></Link></li>
            ))}</ol>
          )}
        </section>
        <section className="lx-section" aria-labelledby="ov-types">
          <div className="lx-section-h"><h2 id="ov-types">記事の多い {top.length} 件の種類</h2></div>
          <ul className="nh-ov-bars">{types.map(([t, n]) => (
            <li key={t} style={{ "--tc": ENTITY_TYPE_COLOR[t] ?? ENTITY_TYPE_COLOR.other, "--tcd": ENTITY_TYPE_COLOR_DARK[t] ?? ENTITY_TYPE_COLOR_DARK.other } as React.CSSProperties}>
              <span>{ENTITY_TYPE_LABEL[t] ?? t}</span><span className="lx-bar"><i style={{ "--p": n / Math.max(1, top.length) } as React.CSSProperties} /></span><span className="num">{n}</span>
            </li>
          ))}</ul>
          <p className="nh-ov-note">AI（無料の LLM）が記事から取り出した物です。間違いを含みます。同じ物の別の表記は、夜に自動で 1 つにまとめます。</p>
          <p className="nh-ov-links"><Link to="/map" className="lx-more">知識の地図で見る<span aria-hidden>›</span></Link><Link to="/moc" className="lx-more">主題の入口から見る<span aria-hidden>›</span></Link></p>
        </section>
      </div>
      <Keys />
    </div>
  );
}

export function EventsOverview() {
  const big = useEvents({ sort: "size", days: 2, primary: false });
  const items = big.data?.items ?? [];
  const lead = items.find((e) => e.summary) ?? items[0];
  const rest = items.filter((e) => e !== lead).slice(0, 10);
  const primary = items.filter((e) => e.has_primary).length;
  return (
    <div className="nh-ov lx-enter" data-testid="split-empty">
      <p className="lx-eyebrow">出来事のまとめ · この 2 日</p>
      {lead ? (
        <Link to={`/events/${lead.id}`} className="nh-ov-lead">
          <span className="nh-ov-t">{lead.title}</span>
          {lead.summary && <span className="nh-ov-sum">{lead.summary}</span>}
          <span className="nh-ov-meta num">記事 {lead.n_articles} 件 · 出どころ {lead.n_sources}{lead.has_primary ? " · 一次情報あり" : ""} · 初報 {sinceLabel(hoursSince(lead.first_at))}</span>
        </Link>
      ) : <p className="nh-ov-t">{big.isLoading ? "読み込み中…" : "この 2 日の出来事はまだありません。"}</p>}
      <div className="nh-ov-stats">
        <div className="lx-stat" data-size="lg"><span className="k">この 2 日の出来事</span><span className="v num">{big.data ? big.data.total.toLocaleString("ja-JP") : "—"}<small>件</small></span></div>
        <div className="lx-stat"><span className="k">大きい {items.length} 件のうち一次情報あり</span><span className="v num">{big.data ? primary : "—"}<small>件</small></span></div>
      </div>
      {rest.length > 0 && (
        <section className="lx-section" aria-labelledby="ov-evs">
          <div className="lx-section-h"><h2 id="ov-evs">続く大きな出来事</h2></div>
          <ul className="nh-evs" data-cols="2">{rest.map((ev) => (
            <li key={ev.id}><Link to={`/events/${ev.id}`}><b className="num">{ev.n_articles}<small>記事</small></b><span><span className="t">{ev.title}</span><span className="m">出どころ {ev.n_sources}{ev.has_primary ? " · 一次情報あり" : ""}</span></span></Link></li>
          ))}</ul>
        </section>
      )}
      <Keys />
    </div>
  );
}
