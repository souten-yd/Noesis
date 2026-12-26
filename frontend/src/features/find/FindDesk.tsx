import { useState } from "react";
/** 探す前の机（PC・1024px〜。docs/design-lux-desktop.md 4.3）。語を入れる前から、探す手がかりを並べる:
 *  最近探した語（この端末だけに覚える）・分野の入口・急に増えた語・この 7 日によく出た物・この 2 日の大きな出来事。
 *  読むのは今ある API を 3 つ（開いたとき 1 回ずつ）: GET /analytics/hot-topics・GET /entities?days=7&sort=count・GET /events?sort=size&days=2。
 *  どれも話題の動き・物・出来事の画面と同じ問い合わせなので、そちらを開いた後なら読み直さない。語を入れたら、この机ごと消える（読まない）。 */
import { Link } from "react-router-dom";
import { useHotTopics } from "../../api/analytics";
import { useEvents } from "../../api/events";
import { useEntities, useNewsChannels } from "../../api/news";
import { Sparkline, TypeBadge } from "../../components/ui";
import { useMediaQuery } from "../../layouts/useShellHooks";

const KEY = "nh-find-recent";
export function readRecent(): string[] {
  try { const v = JSON.parse(localStorage.getItem(KEY) ?? "[]"); return Array.isArray(v) ? v.filter((x) => typeof x === "string").slice(0, 8) : []; } catch { return []; }
}
/** 探した語を覚える（新しい順・8 個まで・この端末だけ）。 */
export function rememberRecent(q: string): void {
  const t = q.trim();
  if (t.length < 2) return;
  try { localStorage.setItem(KEY, JSON.stringify([t, ...readRecent().filter((x) => x !== t)].slice(0, 8))); } catch { /* 覚えられなくても動く */ }
}
const find = (q: string) => `/find?q=${encodeURIComponent(q)}`;

export function FindDesk() {
  const [recent, setRecent] = useState(readRecent);
  const big = useMediaQuery("(min-width: 2200px)") ? 2 : 1;      // 2 列に組む幅では、読み込んだ分から倍の件数を出す（問い合わせは同じ）
  const channels = useNewsChannels().data?.channels ?? [];
  const hot = useHotTopics({ kind: "", lang: "" });
  const things = useEntities({ q: "", type: "", days: 7, sort: "count" });
  const events = useEvents({ sort: "size", days: 2, primary: false });
  const words = [...(hot.data?.top ?? []).slice(0, 6 * big), ...(hot.data?.new ?? []).slice(0, 4 * big)];
  return (
    <div className="nh-desk lx-board" data-testid="find-empty">
      <section className="nh-desk-hero lx-enter">
        <div>
          <p className="lx-eyebrow">書庫をまるごと</p>
          <p className="nh-desk-t">記事・物・資料を、<br />ひとつの語から。</p>
          {/* 入力欄は殻の上の欄 1 つ。ここは、そこへ行く大きな入口（押すと上の欄にカーソルが入る） */}
          <button type="button" className="nh-desk-ask" onClick={() => document.querySelector<HTMLInputElement>('[data-testid="find-input"]')?.focus()}>
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            <span>語を入れると、記事・物・資料をまとめて探します</span><kbd className="lx-kbd">Ctrl K</kbd><kbd className="lx-kbd">/</kbd>
          </button>
        </div>
        <div className="nh-desk-side">
          {recent.length > 0 && (
            <div className="nh-desk-row" data-testid="find-recent"><span className="lx-eyebrow">最近探した語</span>
              {recent.map((r) => <Link key={r} to={find(r)} className="nh-word">{r}</Link>)}
              <button type="button" className="nh-word-clear" data-testid="find-recent-clear" onClick={() => { try { localStorage.removeItem(KEY); } catch { /* 消せなくても動く */ } setRecent([]); }}>消す</button></div>
          )}
          {channels.length > 0 && (
            <div className="nh-desk-row"><span className="lx-eyebrow">分野の入口</span>
              {channels.map((c) => <Link key={c.id} to={`/moc/channel/${encodeURIComponent(c.id)}`} className="nh-word"><i aria-hidden style={{ background: c.color }} />{c.name}</Link>)}</div>
          )}
        </div>
      </section>
      <section className="lx-section lx-span-4 lx-enter" style={{ "--i": 1 } as React.CSSProperties} aria-labelledby="fd-hot">
        <div className="lx-section-h"><h2 id="fd-hot">急に増えた語</h2><Link to="/analytics#sec-hot" className="lx-section-x lx-more">話題の動き<span aria-hidden>›</span></Link></div>
        {words.length === 0 ? <p className="nh-desk-none">{hot.isLoading ? "読み込み中…" : "いまは目立って増えた語はありません。"}</p> : (
          <ol className="nh-hot">{words.map((t, i) => (
            <li key={`${t.kind}-${t.term}`}><Link to={find(t.label)} title={`「${t.label}」で探す`}>
              <span className="n num" aria-hidden>{i + 1}</span><span className="t">{t.label}</span>
              <Sparkline values={t.spark} max={Math.max(1, ...t.spark)} heightClass="h-5" className="s" />
              <span className="g num">{t.count} 件</span></Link></li>
          ))}</ol>
        )}
      </section>
      <section className="lx-section lx-span-4 lx-enter" style={{ "--i": 2 } as React.CSSProperties} aria-labelledby="fd-things">
        <div className="lx-section-h"><h2 id="fd-things">この 7 日によく出た物</h2><Link to="/entities" className="lx-section-x lx-more">物<span aria-hidden>›</span></Link></div>
        {(things.data?.items.length ?? 0) === 0 ? <p className="nh-desk-none">{things.isLoading ? "読み込み中…" : "まだ物がありません。記事から AI が取り出すと、ここに並びます。"}</p> : (
          <ol className="nh-hot" data-cols="thing">{things.data!.items.slice(0, 10 * big).map((e, i) => (
            <li key={e.id}><Link to={`/entities/${e.id}`}>
              <span className="n num" aria-hidden>{i + 1}</span><span className="t">{e.name}</span><TypeBadge type={e.type} />
              <span className="g num">{e.period_count ?? e.article_count} 件</span></Link></li>
          ))}</ol>
        )}
      </section>
      <section className="lx-section lx-span-4 lx-enter" style={{ "--i": 3 } as React.CSSProperties} aria-labelledby="fd-events">
        <div className="lx-section-h"><h2 id="fd-events">この 2 日の大きな出来事</h2><Link to="/events" className="lx-section-x lx-more">出来事<span aria-hidden>›</span></Link></div>
        {(events.data?.items.length ?? 0) === 0 ? <p className="nh-desk-none">{events.isLoading ? "読み込み中…" : "まだ出来事がありません。同じ出来事の記事が 2 件集まると、ここに並びます。"}</p> : (
          <ul className="nh-evs">{events.data!.items.slice(0, 7 * big).map((ev) => (
            <li key={ev.id}><Link to={`/events/${ev.id}`}><b className="num">{ev.n_articles}<small>記事</small></b><span><span className="t">{ev.title}</span><span className="m">出どころ {ev.n_sources}{ev.has_primary ? " · 一次情報あり" : ""}</span></span></Link></li>
          ))}</ul>
        )}
      </section>
    </div>
  );
}
