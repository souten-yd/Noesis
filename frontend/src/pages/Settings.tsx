import { useState, type ReactNode } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { AI_ROUTES, useAi } from "../api/ai";
import { useLink } from "../api/link";
import { DEFAULT_PREFS, useManageList, useNewsChannels, useNewsPrefs, useNewsSettings, useNewsSources } from "../api/news";
import { usePeer } from "../api/peer";
import { useUpdate } from "../api/update";
import { List, ListRow, PageHeader } from "../components/ui";
import { GROUPS, ITEMS, itemPath, type SettingItem } from "../features/settings/items";
import { AttentionCard, ExpertRow, ThemeRow } from "../features/ui/ShellSettings";
import { useExpert } from "../features/ui/useUiPrefs";

const FONT_SIZE = { s: "小", m: "ふつう", l: "大" } as const;

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} data-testid={`settings-group-${title}`} className="space-y-1.5">
      <h2 className="px-1 text-[13px] font-semibold text-zinc-500">{title}</h2>
      <List>{children}</List>
    </section>
  );
}

/** 行の右に出す値。画面がすでに読んでいる query だけを使う（新しい API は作らない）。 */
function useValues(): Record<string, ReactNode> {
  const prefs = useNewsPrefs().data ?? DEFAULT_PREFS;
  const channels = useNewsChannels().data;
  const sources = useManageList().data?.items;      // 取得先の管理と同じ数（status の sources は起動後に取りに行った分だけ）
  const settings = useNewsSettings().data?.settings;
  const link = useLink(false).data;
  const peer = usePeer().data;
  const update = useUpdate(false).data;
  const ai = useAi().data;
  const dot = (ok: boolean) => <span aria-hidden className={`h-2 w-2 rounded-full ${ok ? "bg-emerald-500" : "bg-zinc-400"}`} />;
  return {
    display: FONT_SIZE[prefs.display.font_size],
    channels: channels ? channels.channels.length : undefined,
    sources: sources ? sources.length : undefined,
    translate: settings?.translate ? (settings.translate.engine === "off" ? "切" : "入") : undefined,
    link: link ? <>{dot(link.peers.length > 0)}{link.peers.length > 0 ? "つながっています" : "つながっていません"}</> : undefined,
    peer: peer ? <>{dot(peer.paired && peer.enabled)}{peer.paired ? (peer.enabled ? "つながっています" : "止めています") : "つないでいません"}</> : undefined,
    update: update ? `v${update.version}` : undefined,
    ai: ai ? (ai.paused ? "止めています" : AI_ROUTES.find((r) => r.id === ai.route)?.title) : undefined,
  };
}

/** PC の入口の「今の様子」: 使っている AI・今日の呼び出し・次の取得・取得先・残す件数・版。押すと、その設定へ。
 *  どれも、この画面（と殻）がすでに読んでいる query から作る（問い合わせは足さない）。携帯には出さない。 */
function Now() {
  const ai = useAi().data;
  const channels = useNewsChannels().data;
  const sources = useManageList().data?.items;
  const status = useNewsSources().data;
  const update = useUpdate(false).data;
  const calls = ai ? ai.today.openrouter + ai.today.aonexis : null;
  const last = status?.last.finished ? new Date(status.last.finished) : null;
  const next = last && channels ? new Date(last.getTime() + channels.interval_minutes * 60000) : null;
  const hm = (d: Date) => d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });
  const cells: [string, string, ReactNode, string][] = [
    ["/settings/ai", "使っている AI", ai ? (ai.paused ? "止めています" : AI_ROUTES.find((r) => r.id === ai.route)?.title ?? "—") : "—", ai && !ai.paused ? (ai.route.startsWith("openrouter") ? ai.openrouter.model : ai.aonexis.model) || "" : ""],
    ["/settings/ai", "今日の呼び出し", calls == null ? "—" : calls.toLocaleString(), ai ? `OpenRouter ${ai.today.openrouter} / ${ai.today.openrouter_limit}・失敗 ${ai.today.failed}` : ""],
    ["/settings/rest", "次の取得", status?.running ? "取得中" : next ? hm(next) : "—", last ? `前回 ${hm(last)}・${channels?.interval_minutes ?? "—"} 分ごと` : "まだ取得していません"],
    ["/sources", "取得先", sources ? sources.length.toLocaleString() : "—", channels ? `分野 ${channels.channels.length}` : ""],
    ["/settings/archive", "残す件数", channels ? channels.archive_keep.toLocaleString() : "—", "上限を超えたら古い順に消します"],
    ["/settings/update", "版", update ? `v${update.version}` : "—", update?.update_available && update.latest ? `新しい版 v${update.latest.version}` : "最新です"],
  ];
  return (
    <div className="nh-statstrip nh-now nh-pc-only" data-span data-testid="settings-now" aria-label="今の様子" role="group">
      {cells.map(([to, k, v, sub]) => <Link key={k} to={to}><dl><dt>{k}</dt><dd className="num">{v}</dd></dl>{sub && <small>{sub}</small>}</Link>)}
    </div>
  );
}

/** 設定の一覧。よく変える物（色・エキスパート）と、用事で分けた 5 つのまとまり（読む・AI・つなぐ・時間と保存・このアプリ）。
 *  行を押すと、その項目の画面（/settings/<項目>）か、別のページ（取得先の管理・診断）。 */
export default function SettingsPage() {
  const { hash } = useLocation();
  const [expert] = useExpert();
  const values = useValues();
  if (hash === "#app-update") return <Navigate to="/settings/update" replace />;      // 前の道（#付き）は新しい道へ
  const [find, setFind] = useState("");      // PC の入口だけ: 項目の名前と説明から探す（手元の一覧を絞るだけ。問い合わせはしない）
  const needle = find.trim().toLowerCase();
  const shown = ITEMS.filter((i) => expert || !i.expert);
  const found = needle ? shown.filter((i) => `${i.title} ${i.hint ?? ""}`.toLowerCase().includes(needle)) : [];
  const row = (i: SettingItem) => <ListRow key={i.id} testId={`setting-${i.id}`} title={i.title} hint={i.hint} to={itemPath(i)} chevron value={values[i.id]} />;
  return (
    <div className="nh-page nh-setboard pc-cols mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid="settings-list">
      <PageHeader title="設定" />
      <label className="nh-set-search" data-span>
        <span className="sr-only">設定を探す</span>
        <input type="search" value={find} onChange={(e) => setFind(e.target.value)} placeholder="設定を探す（例: 翻訳・保存・更新）" data-testid="settings-find" />
      </label>
      <Now />
      <AttentionCard />
      <section aria-label="すぐ変える" data-testid="settings-quick" className="space-y-1.5">
        <h2 className="px-1 text-[13px] font-semibold text-zinc-500">すぐ変える</h2>
        <List><ThemeRow /><ExpertRow /></List>
      </section>
      {needle
        ? <section aria-label="見つかった設定" data-testid="settings-found" data-span className="space-y-1.5">
            <h2 className="px-1 text-[13px] font-semibold text-zinc-500">見つかった設定（{found.length}）</h2>
            {found.length > 0 ? <List>{found.map(row)}</List> : <p className="px-1 text-xs text-zinc-500">その語の設定は見つかりません。</p>}
          </section>
        : GROUPS.map((g) => <Group key={g.id} title={g.title}>{shown.filter((i) => i.group === g.id).map(row)}</Group>)}
    </div>
  );
}
