import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { useSwipe } from "../../components/useSwipe";
import { useRebuildStation, useStation, type StationCard, type StationField } from "../../api/station";
import { useToasts } from "../../stores";
import { useExpertOn } from "../ui/useUiPrefs";
import { Clamp } from "../../components/ui";

const external = (url: string) => /^https?:\/\//.test(url);
const inert = (on: boolean) => (on ? ({ inert: "" } as object) : {});
export const weekLabel = (w: string) => { const [, m, d] = w.split("-"); return `${Number(m)}/${Number(d)} の週`; };

/** 1 枚目: 分野の「今週の流れ」。 */
function FlowCard({ field, off, grid = false }: { field: StationField; off: boolean; grid?: boolean }) {
  const flow = <p className="nw-st-flow">{field.flow}</p>;
  return (
    <article className="nw-st-card" data-st-card aria-hidden={off} {...inert(off)} data-testid="station-flow">
      <p className="nw-kicker">今週の流れ · {field.window_from.slice(5).replace("-", "/")} 〜 {field.window_to.slice(5).replace("-", "/")}</p>
      {grid ? <Clamp max={210} testId="flow-clamp">{flow}</Clamp> : flow}
      <p className="nw-muted nw-st-hint">トップニュース {field.cards.length} 件 {grid ? "↓" : "→"}{field.fallback ? "（AI なし・記事の文から）" : ""}</p>
    </article>
  );
}

/** トップニュースカード 1 枚。元の記事・イベント・関係する物へ飛べる。 */
function NewsCardView({ card, field, off }: { card: StationCard; field: StationField; off: boolean }) {
  return (
    <article className="nw-st-card" data-st-card aria-hidden={off} {...inert(off)} data-testid="station-card">
      <p className="nw-kicker">{card.date} · 出どころ {card.n_sources} 件{card.has_primary ? " · 一次情報" : ""}{card.watched ? " · 見張り" : ""}</p>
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

const GAP = 12, MIN_CARD = 260, PEEK = 26;

/** 「今週」の窓の幅から、並べるカードの枚数（1〜3）を決める。1 枚のときは次のカードの端を PEEK px 見せる。 */
function useVisible(win: React.RefObject<HTMLDivElement | null>, on: boolean): number {
  const [vis, setVis] = useState(1);
  useLayoutEffect(() => {
    const el = win.current;
    if (!on || !el || typeof ResizeObserver === "undefined") return;
    const fit = () => setVis(Math.max(1, Math.min(3, Math.floor((el.clientWidth + GAP) / (MIN_CARD + GAP)))));
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [win, on]);
  return on ? vis : 1;
}

/** トップ画面の最上部の「ニュースステーション」。分野を選び、カードを横にめくる（指・矢印・キー）。
 *  variant="week"（新しい今週）: 週の選び方は上の「今週 ▾」へ移し、作り直すボタンと作成に使った AI の名前はエキスパートのときだけ出す。
 *  次のカードの端が見える（1 枚のとき）・幅があれば 2〜3 枚並べる。 */
export function NewsStation({ week = "", onWeek, variant = "legacy", layout = "carousel" }: {
  week?: string; onWeek?: (w: string) => void; variant?: "week" | "legacy";
  /** grid は PC の「今週」: めくらず、今週の流れを上に・トップニュースを切らずに格子で並べる（docs/design-pc-layout.md 3.1） */
  layout?: "carousel" | "grid";
}) {
  const [localWeek, setLocalWeek] = useState("");
  const wk = onWeek ? week : localWeek;
  const setWk = onWeek ?? setLocalWeek;
  const [fid, setFid] = useState("");
  const [index, setIndex] = useState(0);
  const { data, isError } = useStation(wk);
  const rebuild = useRebuildStation();
  const toast = useToasts((s) => s.show);
  const expert = useExpertOn();
  const isWeek = variant === "week";
  const winRef = useRef<HTMLDivElement>(null);
  const grid = layout === "grid";
  const vis = useVisible(winRef, isWeek && !grid);
  const field = data?.fields.find((f) => f.id === fid) ?? data?.fields[0];
  const total = field ? field.cards.length + 1 : 0;
  const count = Math.max(1, total - vis + 1);      // めくれる位置の数（3 枚並べるときは、最後の 3 枚が見える位置まで）
  useEffect(() => { setIndex(0); }, [field?.id, data?.week]);
  const pitch = () => {
    const kids = winRef.current?.querySelectorAll<HTMLElement>("[data-st-card]");
    return kids && kids.length > 1 ? kids[1].offsetLeft - kids[0].offsetLeft : 0;
  };
  const swipe = useSwipe<HTMLDivElement>({ index, count, onIndex: setIndex, mode: "track", pitch: isWeek ? pitch : undefined, pitchKey: vis, disabled: grid });
  if (isError || !data || !field) return null;
  const go = (n: number) => setIndex(Math.max(0, Math.min(count - 1, n)));
  const onKey = (e: KeyboardEvent) => {
    if (grid || (e.target as HTMLElement).closest("input,textarea,select")) return;
    if (e.key === "ArrowRight") { go(index + 1); e.preventDefault(); } else if (e.key === "ArrowLeft") { go(index - 1); e.preventDefault(); }
  };
  const color = { "--ch": field.color, "--st-vis": vis, "--st-peek": isWeek && vis === 1 && total > 1 ? `${PEEK}px` : "0px", "--st-gap": `${GAP}px` } as CSSProperties;
  const run = () => rebuild.mutate("", {
    onSuccess: (r) => toast(r.started ? "作り直しを始めました。数分かかります" : "作成中です", "info"),
    onError: () => toast("作り直せませんでした（管理者だけ）", "error"),
  });
  // 見えている範囲（並べた枚数）の外のカードは、読み上げ・キーの対象から外す
  const off = (i: number) => !grid && (i < index || i >= index + vis);
  const tabs = (
    <div role="tablist" aria-label="分野" className="nw-st-tabs">
      {data.fields.map((f) => (
        <button key={f.id} type="button" role="tab" aria-selected={f.id === field.id} className="nw-btn" style={{ "--ch": f.color } as CSSProperties}
          onClick={() => { setFid(f.id); setIndex(0); }}>{isWeek && <span className="nw-st-fdot" aria-hidden />}{f.name}</button>
      ))}
    </div>
  );
  const expertBox = (!isWeek || expert) && (
    <details className="nw-st-expert" data-testid="station-expert">
      <summary>{isWeek ? "作り方（エキスパート）" : "詳細（エキスパート）"}</summary>
      <p className="nw-muted">作成: {field.day}（{field.model || "記事の文だけ・AI なし"}）。毎日 {data.time} 以降に 1 回、分野ごとに AI を 1 回だけ呼びます。{data.running ? "作成中です。" : ""}</p>
      <button type="button" className="nw-btn" onClick={run} disabled={rebuild.isPending || data.running}>今すぐ作り直す</button>
    </details>
  );
  if (grid) return (
    <section className="nw-st" aria-label="ニュースステーション" data-testid="station" data-variant={variant} data-layout="grid" style={color}>
      {tabs}
      <div className="nw-st-grid" data-testid="station-track" style={{ "--st-n": Math.max(1, field.cards.length) } as CSSProperties}>
        <FlowCard field={field} off={false} grid />
        {field.cards.map((c) => <NewsCardView key={c.key} card={c} field={field} off={false} />)}
      </div>
      {expertBox}
    </section>
  );
  return (
    <section className="nw-st" aria-label="ニュースステーション" data-testid="station" data-variant={variant} onKeyDown={onKey} style={color}>
      {!isWeek && (
        <div className="nw-st-head">
          <h2 className="nw-head nw-st-title">ニュースステーション</h2>
          {data.weeks.length > 1 && (
            <select className="nw-st-week" aria-label="週を選ぶ" value={data.week} onChange={(e) => { setWk(e.target.value); setIndex(0); }}>
              {data.weeks.map((w) => <option key={w} value={w}>{weekLabel(w)}</option>)}
            </select>
          )}
        </div>
      )}
      {tabs}
      <div className="nw-st-stage">
        <button type="button" className="nw-icon nw-st-arrow" aria-label="前のカード" disabled={index === 0} onClick={() => go(index - 1)}>‹</button>
        <div ref={winRef} className="nw-st-window" tabIndex={0} aria-roledescription="カルーセル" aria-label={`${field.name}のカード ${index + 1} / ${count}`}>
          <div ref={swipe.ref} {...swipe.handlers} className="nw-st-track nw-swipe" data-testid="station-track">
            <FlowCard field={field} off={off(0)} />
            {field.cards.map((c, i) => <NewsCardView key={c.key} card={c} field={field} off={off(i + 1)} />)}
          </div>
        </div>
        <button type="button" className="nw-icon nw-st-arrow" aria-label="次のカード" disabled={index >= count - 1} onClick={() => go(index + 1)}>›</button>
      </div>
      <div className="nw-st-dots" aria-hidden>
        {Array.from({ length: count }, (_, i) => <button key={i} type="button" tabIndex={-1} className="nw-st-dot" aria-current={i === index} onClick={() => go(i)} />)}
      </div>
      {expertBox}
    </section>
  );
}
