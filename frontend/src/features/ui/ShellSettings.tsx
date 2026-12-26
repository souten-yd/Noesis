import { DEFAULT_PREFS, useNewsPrefs, useSavePrefs, type NewsPrefs } from "../../api/news";
import { AttentionRows, List, ListRow, Segmented } from "../../components/ui";
import { useTheme, type Theme } from "../../stores";
import { Card } from "../news/settingsUi";
import { useAttention } from "./useAttention";
import { useExpert, useNavStyle } from "./useUiPrefs";

const NAV_STYLES: ["menu" | "tabs", string][] = [["menu", "メニュー"], ["tabs", "下のタブ"]];

/** 設定のいちばん上の「要対応」（どの画面の印とも同じ集め方・docs/UI-REDESIGN.md 2.4）。無いときは何も出さない。 */
export function AttentionCard() {
  const { items } = useAttention();
  if (items.length === 0) return null;
  return (
    <Card id="settings-attention" title="要対応" hint="押すと、直す画面へ行きます。">
      <AttentionRows items={items} itemTestId="attention-inline-item" />
    </Card>
  );
}

/** 表示: 移動の仕方（案 A・B）。色・動き・エキスパートは LookGroup。 */
export function ShellCard() {
  const [navStyle, setNavStyle] = useNavStyle();
  return (
    <Card id="shell-display" title="移動の仕方" hint="移動の仕方はあなたのアカウントに保存されます。">
      <div className="space-y-1.5">
        <Segmented label="移動の仕方" testId="nav-style" value={navStyle} onChange={setNavStyle} items={NAV_STYLES} stretch className="flex-nowrap" />
        <p className="text-[11px] leading-relaxed text-zinc-500">メニュー: 左上の ☰ か、画面を右へ引いて出します。下のタブ: 行き先をいつも下に並べます。</p>
      </div>
    </Card>
  );
}

const THEMES: [Theme, string][] = [["system", "自動"], ["light", "ライト"], ["dark", "ダーク"]];

/** 色（端末ごと）。設定の一覧の上と「表示」の両方で同じ部品を使う。 */
export function ThemeRow() {
  const theme = useTheme((s) => s.theme);
  const setTheme = useTheme((s) => s.setTheme);
  return <ListRow title="色" value={<Segmented label="テーマ" value={theme} onChange={setTheme} items={THEMES} className="flex-nowrap" />} />;
}

/** 動きを減らす（あなたのアカウントに保存）。 */
export function MotionRow() {
  const q = useNewsPrefs();
  const save = useSavePrefs();
  const prefs: NewsPrefs = q.data ?? DEFAULT_PREFS;
  return <ListRow title="動きを減らす" hint="テロップ・点滅を止めます" value={
    <input type="checkbox" role="switch" aria-label="動きを減らす" data-testid="reduce-motion" checked={prefs.display.reduce_motion} disabled={!q.data}
      onChange={(e) => save.mutate({ ...prefs, display: { ...prefs.display, reduce_motion: e.target.checked } })} className="h-6 w-6" />} />;
}

/** エキスパートモード（全体で 1 つ・docs/UI-REDESIGN.md 2.3）。入にすると、細かい項目が一覧と各項目の画面に出る。利用者ごとに覚える。
 *  設定の一覧の上と「表示」の両方で同じ部品を使う。 */
export function ExpertRow() {
  const [expert, setExpert] = useExpert();
  return (
    <div className="flex min-h-[52px] flex-wrap items-center gap-x-3 gap-y-2 py-2.5 pl-4 pr-3.5">
      <span className="min-w-0 flex-1 basis-40"><span className="block text-[15px] font-semibold leading-snug">エキスパートモード</span>
        <span className="mt-0.5 block text-xs leading-snug text-zinc-500">細かい設定と中の状態を出します。あなたのアカウントに保存されます。</span></span>
      <Segmented label="エキスパートモード" testId="expert-mode" value={expert ? "on" : "off"} onChange={(v) => setExpert(v === "on")} items={[["off", "切"], ["on", "入"]]} />
    </div>
  );
}

/** 「表示」の画面の頭: 色・動き・エキスパート。 */
export function LookGroup() {
  return (
    <section aria-label="色と動き" className="space-y-1.5">
      <h2 className="px-1 text-[13px] font-semibold text-zinc-500">色と動き</h2>
      <List><ThemeRow /><MotionRow /><ExpertRow /></List>
    </section>
  );
}
