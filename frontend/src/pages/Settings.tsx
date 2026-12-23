import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { AI_ROUTES, useAi } from "../api/ai";
import { useLink } from "../api/link";
import { DEFAULT_PREFS, useNewsChannels, useNewsPrefs, useNewsSettings, useNewsSources, useSavePrefs, type NewsPrefs } from "../api/news";
import { usePeer } from "../api/peer";
import { useUpdate } from "../api/update";
import { List, ListRow, PageHeader, Segmented } from "../components/ui";
import { GROUPS, ITEMS, itemPath, type SettingItem } from "../features/settings/items";
import { AttentionCard, ExpertCard } from "../features/ui/ShellSettings";
import { useExpert } from "../features/ui/useUiPrefs";
import { useTheme, type Theme } from "../stores";

const THEMES: [Theme, string][] = [["system", "自動"], ["light", "ライト"], ["dark", "ダーク"]];
const FONT_SIZE = { s: "小", m: "ふつう", l: "大" } as const;

function Group({ title, expert = false, children }: { title: string; expert?: boolean; children: ReactNode }) {
  return (
    <section aria-label={title} data-testid={`settings-group-${title}`} className="space-y-1.5">
      <h2 className="flex items-center gap-2 px-1 text-[13px] font-semibold text-zinc-500">{title}{expert && <span className="rounded-full border border-zinc-300 px-2 py-0.5 text-[10px] font-medium dark:border-zinc-700">エキスパート</span>}</h2>
      <List>{children}</List>
    </section>
  );
}

/** 行の右に出す値。画面がすでに読んでいる query だけを使う（新しい API は作らない）。 */
function useValues(): Record<string, ReactNode> {
  const prefs = useNewsPrefs().data ?? DEFAULT_PREFS;
  const channels = useNewsChannels().data;
  const sources = useNewsSources().data?.sources;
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

/** 設定の一覧。「普段」の 5 つのまとまり（表示・読むもの・AI・つなぐ・アプリ）、エキスパートの入・切、エキスパートのまとまり（集める・ためる・調べる）。
 *  行を押すと、その項目の画面（/settings/<項目>）か、別のページ（取得先の管理・診断）。 */
export default function SettingsPage() {
  const { hash } = useLocation();
  const [expert] = useExpert();
  const values = useValues();
  const prefsQ = useNewsPrefs();
  const savePrefs = useSavePrefs();
  const theme = useTheme((s) => s.theme);
  const setTheme = useTheme((s) => s.setTheme);
  if (hash === "#app-update") return <Navigate to="/settings/update" replace />;      // 前の道（#付き）は新しい道へ
  const prefs: NewsPrefs = prefsQ.data ?? DEFAULT_PREFS;
  const setReduceMotion = (on: boolean) => { if (prefsQ.data) savePrefs.mutate({ ...prefs, display: { ...prefs.display, reduce_motion: on } }); };
  const row = (i: SettingItem) => {
    const soon = i.id === "assistant";
    return <ListRow key={i.id} testId={`setting-${i.id}`} title={i.title} hint={i.hint} to={soon ? undefined : itemPath(i)} chevron={!soon}
      value={soon ? <span className="rounded-full border border-zinc-300 px-2 py-0.5 text-[11px] dark:border-zinc-700">準備中</span> : values[i.id]} />;
  };
  const groupRows = (id: string) => ITEMS.filter((i) => i.group === id && (expert || !i.expert)).map(row);
  const display = ITEMS.find((i) => i.id === "display")!;
  return (
    <div className="nh-page pc-cols mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid="settings-list">
      <PageHeader title="設定" />
      <AttentionCard />
      <Group title="表示">
        <ListRow title="色" value={<Segmented label="テーマ" value={theme} onChange={setTheme} items={THEMES} className="flex-nowrap" />} />
        {row(display)}
        <ListRow title="動きを減らす" hint="テロップ・点滅を止めます" value={
          <input type="checkbox" role="switch" aria-label="動きを減らす" data-testid="reduce-motion" checked={prefs.display.reduce_motion} disabled={!prefsQ.data}
            onChange={(e) => setReduceMotion(e.target.checked)} className="h-6 w-6" />} />
      </Group>
      {GROUPS.filter((g) => !g.expert).map((g) => <Group key={g.id} title={g.title}>{groupRows(g.id)}</Group>)}
      <ExpertCard />
      {expert && GROUPS.filter((g) => g.expert).map((g) => <Group key={g.id} title={g.title} expert>{groupRows(g.id)}</Group>)}
    </div>
  );
}
