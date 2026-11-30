import { useEffect, useState, type CSSProperties, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { useSwipe } from "../../components/useSwipe";
import { useRebuildStation, useStation, type StationCard, type StationField } from "../../api/station";
import { useToasts } from "../../stores";

const external = (url: string) => /^https?:\/\//.test(url);
const inert = (on: boolean) => (on ? ({ inert: "" } as object) : {});
const weekLabel = (w: string) => { const [, m, d] = w.split("-"); return `${Number(m)}/${Number(d)} の週`; };

/** 1 枚目: 分野の「今週の流れ」。 */
function FlowCard({ field, off }: { field: StationField; off: boolean }) {
  return (
    <article className="nw-st-card" aria-hidden={off} {...inert(off)} data-testid="station-flow">
      <p className="nw-kicker">今週の流れ · {field.window_from.slice(5).replace("-", "/")} 〜 {field.window_to.slice(5).replace("-", "/")}</p>
      <p className="nw-st-flow">{field.flow}</p>
      <p className="nw-muted nw-st-hint">{field.cards.length} 件のトップニュース。横にめくると時系列で見られます{field.fallback ? "（AI を使えなかったため、記事の文で作っています）" : ""}</p>
    </article>
  );
}

/** トップニュースカード 1 枚。元の記事・イベント・関係する物へ飛べる。 */
function NewsCardView({ card, field, off }: { card: StationCard; field: StationField; off: boolean }) {
  return (
    <article className="nw-st-card" aria-hidden={off} {...inert(off)} data-testid="station-card">
      <p className="nw-kicker">{card.date} · 出どころ {card.n_sources} 件{card.has_primary ? " · 一次情報" : ""}{card.watched ? " · ウォッチ" : ""}</p>
      <h3 className="nw-st-headline">{card.headline}</h3>
      <p className="nw-st-summary">{card.summary}</p>
      <p className="nw-st-links">
        {card.url && <a href={card.url} className="nw-btn" {...(external(card.url) ? { target: "_blank", rel: "noopener noreferrer" } : {})}>元の記事（{card.source}）</a>}
        {card.event_id && card.n_articles > 1 && <Link to={`/events/${card.event_id}`} className="nw-btn">同じ出来事の記事 {card.n_articles} 件</Link>}
      </p>
      {card.things.length > 0 && (
        <p className="nw-st-things" aria-label="関係する物">
          {card.things.map((t) => <Link key={t.id} to={`/entities/${t.id}`} className="nw-badge line">{t.name}</Link>)}
        </p>
      )}
      {!card.ai && !field.fallback && <p className="nw-muted nw-st-hint">この要約は記事の文のままです</p>}
    </article>
  );
}

/** トップ画面の最上部の「ニュースステーション」。分野を選び、カードを横にめくる（指・矢印・キー）。 */
export function NewsStation() {
  const [week, setWeek] = useState("");
  const [fid, setFid] = useState("");
  const [index, setIndex] = useState(0);
  const { data, isError } = useStation(week);
  const rebuild = useRebuildStation();
  const toast = useToasts((s) => s.show);
  const field = data?.fields.find((f) => f.id === fid) ?? data?.fields[0];
  const count = field ? field.cards.length + 1 : 0;
  useEffect(() => { setIndex(0); }, [field?.id, data?.week]);
  const swipe = useSwipe<HTMLDivElement>({ index, count, onIndex: setIndex, mode: "track" });
  if (isError || !data || !field) return null;
  const go = (n: number) => setIndex(Math.max(0, Math.min(count - 1, n)));
  const onKey = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest("input,textarea,select")) return;
    if (e.key === "ArrowRight") { go(index + 1); e.preventDefault(); } else if (e.key === "ArrowLeft") { go(index - 1); e.preventDefault(); }
  };
  const color = { "--ch": field.color } as CSSProperties;
  const run = () => rebuild.mutate("", {
    onSuccess: (r) => toast(r.started ? "作り直しを始めました。数分かかります" : "作成中です", "info"),
    onError: () => toast("作り直せませんでした（管理者だけ）", "error"),
  });
  return (
    <section className="nw-st" aria-label="ニュースステーション" data-testid="station" onKeyDown={onKey} style={color}>
      <div className="nw-st-head">
        <h2 className="nw-head nw-st-title">ニュースステーション</h2>
        {data.weeks.length > 1 && (
          <select className="nw-st-week" aria-label="週を選ぶ" value={data.week} onChange={(e) => { setWeek(e.target.value); setIndex(0); }}>
            {data.weeks.map((w) => <option key={w} value={w}>{weekLabel(w)}</option>)}
          </select>
        )}
      </div>
      <div role="tablist" aria-label="分野" className="nw-st-tabs">
        {data.fields.map((f) => (
          <button key={f.id} type="button" role="tab" aria-selected={f.id === field.id} className="nw-btn" style={{ "--ch": f.color } as CSSProperties}
            onClick={() => { setFid(f.id); setIndex(0); }}>{f.name}</button>
        ))}
      </div>
      <div className="nw-st-stage">
        <button type="button" className="nw-icon nw-st-arrow" aria-label="前のカード" disabled={index === 0} onClick={() => go(index - 1)}>‹</button>
        <div className="nw-st-window" tabIndex={0} aria-roledescription="カルーセル" aria-label={`${field.name}のカード ${index + 1} / ${count}`}>
          <div ref={swipe.ref} {...swipe.handlers} className="nw-st-track nw-swipe" data-testid="station-track">
            <FlowCard field={field} off={index !== 0} />
            {field.cards.map((c, i) => <NewsCardView key={c.key} card={c} field={field} off={index !== i + 1} />)}
          </div>
        </div>
        <button type="button" className="nw-icon nw-st-arrow" aria-label="次のカード" disabled={index >= count - 1} onClick={() => go(index + 1)}>›</button>
      </div>
      <div className="nw-st-dots" aria-hidden>
        {Array.from({ length: count }, (_, i) => <button key={i} type="button" tabIndex={-1} className="nw-st-dot" aria-current={i === index} onClick={() => go(i)} />)}
      </div>
      <details className="nw-st-expert">
        <summary>詳細（エキスパート）</summary>
        <p className="nw-muted">作成: {field.day}（{field.model || "記事の文だけ・AI なし"}）。毎日 {data.time} 以降に 1 回、分野ごとに AI を 1 回だけ呼びます。{data.running ? "作成中です。" : ""}</p>
        <button type="button" className="nw-btn" onClick={run} disabled={rebuild.isPending || data.running}>今すぐ作り直す</button>
      </details>
    </section>
  );
}
