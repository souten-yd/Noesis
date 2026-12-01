/** 新しい「今週」（トップ）。docs/UI-REDESIGN.md 3.1・ui-mock/home.html。
 *  上の行（題「今週」・週と取り直しのメニュー・検索・選ぶ並び）と、ステーション中心の本体（まとめ・新着・動き・急に増えた語）。
 *  色は news.css の `.nw[data-design="week"]` が殻の色（Tailwind の zinc・accent）に合わせる。 */
import { useEffect, useRef, type CSSProperties } from "react";
import { Menu, EmptyState, List, ListRow } from "../../components/ui";
import { relativeTime, useNewsAction, useNewsItems, useNewsPrefs, useSavePrefs, type NewsItem } from "../../api/news";
import { useExpertOn } from "../ui/useUiPrefs";
import { useStation } from "../../api/station";
import { useWatchChanges } from "../../api/watch";
import { HotMini } from "../analytics/HotMini";
import { ArticleLink } from "./ArticleLink";
import { DigestCards } from "./DigestCards";
import { NewsStation, weekLabel } from "./NewsStation";
import { shownTitle } from "./TranslatedMark";

export type WeekTab = "home" | "latest" | "archive";
export const WEEK_TABS = [["home", "今週"], ["latest", "新着"], ["archive", "アーカイブ"]] as const;

interface Field { id: string; name: string; color: string; number: number }

/** 上の行。題「今週」・「M/D の週 ▾」（週の選び方と取り直し）・検索・選ぶ並び。 */
export function WeekBar({ tab, onTab, week, onWeek, onRefresh, refreshing, searchOpen, onSearchOpen, draft, onDraft }: {
  tab: WeekTab; onTab: (t: WeekTab) => void; week: string; onWeek: (w: string) => void; onRefresh: () => void; refreshing: boolean;
  searchOpen: boolean; onSearchOpen: (open: boolean) => void; draft: string; onDraft: (v: string) => void;
}) {
  const station = useStation(week);
  const weeks = station.data?.weeks ?? [];
  const current = station.data?.week ?? "";
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (searchOpen) input.current?.focus({ preventScroll: true }); }, [searchOpen]);
  const open = searchOpen || draft !== "";
  return (
    <header data-testid="news-bar" data-search={open ? "open" : "closed"} className="wk-bar">
      <div className="flex min-w-0 items-center gap-2">
        <h1 className="nw-head wk-title">今週</h1>
        <Menu label="週を選ぶ・取り直す" testId="week-menu"
          items={[
            ...weeks.map((w) => ({ id: `week-${w}`, label: `${w === current ? "✓ " : "　"}${weekLabel(w)}`, onSelect: () => onWeek(w === weeks[0] ? "" : w) })),
            { id: "refresh", label: refreshing ? "取り直しています…" : "取り直す（新着を集める）", onSelect: onRefresh, divider: weeks.length > 0 },
          ]}
          buttonClassName="wk-weekbtn" trigger={<>{current ? weekLabel(current) : "週"}<span aria-hidden className="ml-1 text-[11px]">▾</span></>} />
        <span className="flex-1" />
        {!open && (
          <button type="button" className="wk-iconbtn" aria-label="検索を開く" title="検索" aria-expanded={false} onClick={() => onSearchOpen(true)}>
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
          </button>
        )}
      </div>
      {open && (
        <div className="wk-search">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden className="shrink-0 text-zinc-500"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
          <input ref={input} type="search" aria-label="アーカイブ全体を検索" value={draft} onChange={(e) => onDraft(e.target.value)} placeholder="アーカイブ全体を検索" />
          <button type="button" aria-label="検索を閉じる" className="wk-iconbtn !h-9 !w-9" onClick={() => { onSearchOpen(false); onDraft(""); }}>×</button>
        </div>
      )}
      <div className="wk-seg" role="tablist" aria-label="表示">
        {WEEK_TABS.map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id} aria-pressed={tab === id} onClick={() => onTab(id)}>{label}</button>
        ))}
      </div>
    </header>
  );
}

/** 新着の 1 行: 分野の点・分野名・出どころ・時刻・題・保存。 */
function WeekItem({ item, field }: { item: NewsItem; field?: Field }) {
  const act = useNewsAction();
  return (
    <article className="wk-item" data-testid="week-item" style={field ? ({ "--ch": field.color } as CSSProperties) : undefined}>
      <div className="min-w-0 flex-1">
        <p className="wk-kicker"><span className="wk-dot" aria-hidden />{field && <span>{field.name} · </span>}<span className="truncate">{item.source}</span><span> · {relativeTime(item.published_at)}</span></p>
        <h3 className="wk-item-title"><ArticleLink item={item} onOpen={() => act.mutate({ id: item.id, action: "open" })}>{shownTitle(item)}</ArticleLink></h3>
      </div>
      <button type="button" className="wk-iconbtn" aria-pressed={item.state.star} aria-label={item.state.star ? "保存を外す" : "保存"} title="保存"
        onClick={() => act.mutate({ id: item.id, action: "star", on: !item.state.star })}>{item.state.star ? "★" : "☆"}</button>
    </article>
  );
}

/** 動き: 見張っている物に変化があるときだけ 1 行（押すと動きの画面）。 */
function MovesRow() {
  const changes = useWatchChanges();
  const d = changes.data;
  if (!d || !d.watched || d.changed === 0) return null;
  const names = d.items.filter((i) => !i.quiet).slice(0, 3).map((i) => i.thing.name).join(" · ");
  return (
    <section aria-labelledby="wk-moves">
      <div className="wk-sec"><h2 id="wk-moves">動き</h2></div>
      <List><ListRow to="/watch" testId="week-moves" title={`見張っている物に動き ${d.changed} 件`} hint={names || undefined} /></List>
    </section>
  );
}

/** 前のトップに戻す（エキスパートのときだけ・1〜2 版のあいだ置いて段 9 で消す案。利用者の決定 2026-12-01 7 章 2）。
 *  古いデザインの選び方は 設定 → 表示のデザイン（エキスパート）にもある。 */
function BackToOldTop() {
  const expert = useExpertOn();
  const { data } = useNewsPrefs();
  const save = useSavePrefs();
  if (!expert || !data) return null;
  return (
    <div className="order-6 flex flex-wrap items-center justify-center gap-3 border-t border-zinc-200 pt-4 text-xs text-zinc-500 dark:border-zinc-800 lg:col-span-2" data-testid="week-expert">
      <span>古い形のトップ（放送・マガジン・新聞・経済紙・テキスト）も選べます。</span>
      <button type="button" className="nw-btn" data-testid="back-to-old-top" disabled={save.isPending}
        onClick={() => save.mutate({ ...data, display: { ...data.display, design: "broadcast" } })}>前のトップに戻す</button>
    </div>
  );
}

/** 今週のタブの本体。ステーション → まとめ → 新着 3 件 → 動き → 急に増えた語。PC は右に 340px の列（まとめ・動き・急に増えた語）。 */
export function WeekHome({ week, onWeek, channels, onTopic, onChannel, onLatest, onRefresh, refreshing, lastFetched }: {
  week: string; onWeek: (w: string) => void; channels: Field[]; onTopic: (t: string) => void; onChannel: (id: string) => void;
  onLatest: () => void; onRefresh: () => void; refreshing: boolean; lastFetched?: string;
}) {
  const latest = useNewsItems({ view: "latest", kinds: "", q: "", date: "", topic: "", source: "", channel: "" }, true);
  const byId = new Map(channels.map((c) => [c.id, c]));
  const rows = (latest.data?.pages.flatMap((p) => p.items) ?? []).filter((i) => !i.state.hide).slice(0, 3);
  return (
    <div className="flex flex-col gap-6 lg:grid lg:grid-cols-[minmax(0,1fr)_340px] lg:gap-x-8 lg:gap-y-6" data-testid="week-home">
      <div className="order-1 min-w-0 lg:col-start-1 lg:row-start-1"><NewsStation variant="week" week={week} onWeek={onWeek} /></div>
      <div className="contents min-w-0 lg:col-start-2 lg:row-start-1 lg:row-span-2 lg:flex lg:flex-col lg:gap-6">
        <div className="order-2 min-w-0">
          <div className="wk-sec"><h2>まとめ</h2></div>
          <DigestCards onTopic={onTopic} channels={channels} onChannel={onChannel} />
        </div>
        <div className="order-4 flex min-w-0 flex-col gap-6">
          <MovesRow />
          <HotMini />
        </div>
      </div>
      <section aria-labelledby="wk-new" className="order-3 min-w-0 lg:col-start-1 lg:row-start-2">
        <div className="wk-sec"><h2 id="wk-new">新着</h2><button type="button" className="wk-link" onClick={onLatest}>すべて見る</button></div>
        {latest.isLoading ? <div className="nw-skel" aria-busy="true" aria-label="読み込み中" style={{ minHeight: 160 }} /> : latest.isError ? (
          <p role="alert" className="nw-note">記事を読み込めませんでした。</p>
        ) : rows.length === 0 ? (
          <EmptyState title="まだ記事がありません" hint="取得すると、ここに新着が並びます。" action={<button type="button" className="nw-btn on" onClick={onRefresh} disabled={refreshing}>今すぐ取得する</button>} />
        ) : (
          <div className="wk-items">{rows.map((it) => <WeekItem key={it.id} item={it} field={it.channel ? byId.get(it.channel) : undefined} />)}</div>
        )}
      </section>
      <BackToOldTop />
      {lastFetched && <p className="order-5 text-center text-[11px] text-zinc-500 lg:col-span-2">最後に取得: {lastFetched}</p>}
    </div>
  );
}
