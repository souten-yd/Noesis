import { AttentionRows, List, Segmented } from "../../components/ui";
import { writeLegacyMenu } from "../../layouts/nav";
import { useLegacyMenu } from "../../layouts/useShellHooks";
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

/** 表示: 移動の仕方（案 A・B）。テーマ（色）は設定の一覧の中の行。エキスパートのときだけ「前のメニューに戻す」（段 1 の 1 版のあいだ・段 9 で消す）。 */
export function ShellCard() {
  const [navStyle, setNavStyle] = useNavStyle();
  const [expert] = useExpert();
  const legacy = useLegacyMenu();
  return (
    <Card id="shell-display" title="表示" hint="移動の仕方はあなたのアカウントに保存されます。">
      <div className="space-y-1.5">
        <p className="text-xs text-zinc-500">移動の仕方</p>
        <Segmented label="移動の仕方" testId="nav-style" value={navStyle} onChange={setNavStyle} items={NAV_STYLES} stretch className="flex-nowrap" />
        <p className="text-[11px] leading-relaxed text-zinc-500">メニュー: 左上の ☰ か、画面を右へ引いて出します。下のタブ: 行き先をいつも下に並べます。</p>
      </div>
      {expert && (
        <label className="flex min-h-11 items-center gap-3 text-sm">
          <input type="checkbox" data-testid="legacy-menu" checked={legacy} onChange={(e) => writeLegacyMenu(e.target.checked)} className="h-5 w-5" />
          <span>前のメニューに戻す<span className="block text-[11px] text-zinc-500">9 つの行き先の古い形です。次の版で無くなります。</span></span>
        </label>
      )}
    </Card>
  );
}

/** エキスパートモード（全体で 1 つ・設定の一覧の「くわしく」・docs/UI-REDESIGN.md 2.3）。入にすると、細かい項目が一覧と各項目の画面に出る。利用者ごとに覚える。 */
export function ExpertCard() {
  const [expert, setExpert] = useExpert();
  return (
    <section aria-label="くわしく" className="space-y-1.5">
      <h2 className="px-1 text-[13px] font-semibold text-zinc-500">くわしく</h2>
      <List>
        <div className="flex min-h-[52px] flex-wrap items-center gap-x-3 gap-y-2 py-2.5 pl-4 pr-3.5">
          <span className="min-w-0 flex-1 basis-40"><span className="block text-[15px] font-semibold leading-snug">エキスパートモード</span>
            <span className="mt-0.5 block text-xs leading-snug text-zinc-500">細かい設定と中の状態を出します。あなたのアカウントに保存されます。</span></span>
          <Segmented label="エキスパートモード" testId="expert-mode" value={expert ? "on" : "off"} onChange={(v) => setExpert(v === "on")} items={[["off", "切"], ["on", "入"]]} />
        </div>
      </List>
    </section>
  );
}
