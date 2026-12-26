/** 新しい「今週」（トップ）。docs/UI-REDESIGN.md 3.1・ui-mock/home.html。
 *  上の行（題「今週」・週と取り直しのメニュー・検索・選ぶ並び）と、ステーション中心の本体（まとめ・新着・動き・急に増えた語）。
 *  色は news.css の `.nw[data-design="week"]` が殻の色（Tailwind の zinc・accent）に合わせる。 */
import { useEffect, useRef } from "react";
import { Menu, EmptyState, List, ListRow } from "../../components/ui";
import { useNewsItems, useNewsPrefs, useSavePrefs } from "../../api/news";
import { useExpertOn } from "../ui/useUiPrefs";
import { useStation } from "../../api/station";
import { useWatchChanges } from "../../api/watch";
import { HotBoard, HotMini } from "../analytics/HotMini";
import { ArticleRow } from "./ArticleSheet";
import { DigestBrief } from "./DigestBrief";
import { useMediaQuery } from "../../layouts/useShellHooks";
import { NewsStation, weekLabel } from "./NewsStation";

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

/** 動き: 見張っている物に変化があるときだけ 1 行（押すと動きの画面）。 */
function MovesRow() {
  const changes = useWatchChanges();
  const d = changes.data;
  if (!d || !d.watched || d.changed === 0) return null;
  const top = d.items.filter((i) => !i.quiet).slice(0, 2);   // 先頭 2 件。名前と、あれば変化点の 1 行目
  const names = top.map((i) => (i.change_points[0] ? `${i.thing.name}: ${i.change_points[0].line}` : i.thing.name)).join(" / ");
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
    <div className="flex flex-wrap items-center justify-center gap-3 border-t border-zinc-200 pt-4 text-xs text-zinc-500 dark:border-zinc-800" data-testid="week-expert">
      <span>古い形のトップ（放送・マガジン・新聞・経済紙・テキスト）も選べます。</span>
      <button type="button" className="nw-btn" data-testid="back-to-old-top" disabled={save.isPending}
        onClick={() => save.mutate({ ...data, display: { ...data.display, design: "broadcast" } })}>前のトップに戻す</button>
    </div>
  );
}

/** PC の配置に切り替える幅（左の帯 256px を引いても主の列が 760px 以上ある）。docs/design-pc-layout.md 2 章。 */
export const WIDE = "(min-width: 1024px)";
/** 一面の組み（要点の右に新着）に切り替える幅。 */
const FRONT = "(min-width: 1500px)";

/** 今週のタブの本体（docs/design-pc-layout.md 3.1）。上から: 要点（全体の 3 行）→ 分野ごとの今週（流れとトップニュース）→ 新着 → 動き・急に増えた語。
 *  携帯: 1 列・分野のカードは指でめくる。PC（1024px 以上）: 分野のカードはめくらず格子で全部見せ、新着の右に補助の列（動き・急に増えた語）。
 *  以前の「まとめ」の 2 つのバブルは出さない（要点と分野のカードが役目を持つ。全文は要点の「全文と出典」とアーカイブ）。 */
export function WeekHome({ week, onWeek, channels, onTopic, onChannel, onLatest, onRefresh, refreshing, lastFetched }: {
  week: string; onWeek: (w: string) => void; channels: Field[]; onTopic: (t: string) => void; onChannel: (id: string) => void;
  onLatest: () => void; onRefresh: () => void; refreshing: boolean; lastFetched?: string;
}) {
  const wide = useMediaQuery(WIDE);
  const front = useMediaQuery(FRONT);
  const prefs = useNewsPrefs().data;
  const latest = useNewsItems({ view: "latest", kinds: "", q: "", date: "", topic: "", source: "", channel: "" }, true);
  const byId = new Map(channels.map((c) => [c.id, c]));
  const rows = (latest.data?.pages.flatMap((p) => p.items) ?? []).filter((i) => !i.state.hide).slice(0, front ? 6 : 3);
  const fields = (
    <section aria-labelledby="wk-fields" className="wk-area-fields min-w-0">
      <div className="wk-sec"><h2 id="wk-fields">分野ごとの今週</h2></div>
      <NewsStation variant="week" week={week} onWeek={onWeek} layout={wide ? "grid" : "carousel"} />
    </section>
  );
  const news = (
    <section aria-labelledby="wk-new" className="wk-area-latest min-w-0">
      <div className="wk-sec"><h2 id="wk-new">新着</h2><button type="button" className="wk-link" onClick={onLatest}>すべて見る</button></div>
      {latest.isLoading ? <div className="nw-skel" aria-busy="true" aria-label="読み込み中" style={{ minHeight: 160 }} /> : latest.isError ? (
        <p role="alert" className="nw-note">記事を読み込めませんでした。</p>
      ) : rows.length === 0 ? (
        <EmptyState title="まだ記事がありません" hint="取得すると、ここに新着が並びます。" action={<button type="button" className="nw-btn on" onClick={onRefresh} disabled={refreshing}>今すぐ取得する</button>} />
      ) : (
        <List>{rows.map((it) => <ArticleRow key={it.id} testId="week-item" item={it} field={it.channel ? byId.get(it.channel) : undefined} dimRead thumb={wide && prefs?.display.images !== false} />)}</List>
      )}
    </section>
  );
  // PC（1024px〜）: 一面の組み（docs/design-lux-desktop.md 4.1）。区画の置き場所は幅で変える（study.css の .wk-front）:
  //   〜1499px＝要点／分野／新着＋脇、1500px〜＝要点の右に新着・下に分野・急に増えた語は横の帯、2200px〜＝要点・新着・急に増えた語が 3 列。
  if (wide) return (
    <div className="wk-front" data-testid="week-home" data-layout="wide">
      <DigestBrief onTopic={onTopic} channels={channels} onChannel={onChannel} />
      {news}
      {fields}
      <aside aria-label="動きと急に増えた語" className="wk-area-aside flex min-w-0 flex-col gap-6">
        <MovesRow />
        <HotBoard limit={front ? 8 : 5} />
      </aside>
      <div className="wk-area-foot">
        <BackToOldTop />
        {lastFetched && <p className="text-center text-[11px] text-zinc-500">最後に取得: {lastFetched}</p>}
      </div>
    </div>
  );
  return (
    <div className="flex flex-col gap-6" data-testid="week-home" data-layout="narrow">
      <DigestBrief onTopic={onTopic} channels={channels} onChannel={onChannel} />
      {fields}
      {news}
      <aside aria-label="動きと急に増えた語" className="flex min-w-0 flex-col gap-6">
        <MovesRow />
        <HotMini />
      </aside>
      <BackToOldTop />
      {lastFetched && <p className="text-center text-[11px] text-zinc-500">最後に取得: {lastFetched}</p>}
    </div>
  );
}
