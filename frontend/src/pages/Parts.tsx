import { useState } from "react";
import { Attention, List, ListRow, Menu, PageHeader, Segmented, Sheet } from "../components/ui";
import { useAttention } from "../features/ui/useAttention";
import { useExpert, useNavStyle } from "../features/ui/useUiPrefs";
import { primary } from "../features/news/settingsUi";

/** 新しい部品の見本（docs/UI-REDESIGN.md 段 0）。メニューには出さない（/parts を直接開く）。部品の試験（e2e/look.spec.ts）の足場でもある。
 *  段 1 以降で部品が実画面に使われたら、この見本は部品の一覧として残すか消すかを決める。 */
export default function PartsPage() {
  const [sheet, setSheet] = useState(false);
  const [picked, setPicked] = useState("");
  const [expert, setExpert] = useExpert();
  const [nav, setNav] = useNavStyle();
  const attention = useAttention();
  return (
    <div className="mx-auto max-w-3xl space-y-6 p-4 md:p-7">
      <PageHeader title="部品の見本" lead="新しい画面の部品を並べています。普段は使いません。" actions={<><Attention items={attention.items} testId="parts-attention" /><Menu label="見本のメニュー" items={[
        { id: "save", label: "保存", onSelect: () => setPicked("保存") },
        { id: "copy", label: "リンクを写す", onSelect: () => setPicked("リンクを写す") },
        { id: "hide", label: "隠す", danger: true, divider: true, onSelect: () => setPicked("隠す") },
      ]} /></>} />
      <section aria-label="一覧" className="space-y-2">
        <h2 className="text-[11px] font-semibold text-zinc-500">一覧（ListRow）</h2>
        <List testId="parts-list">
          <ListRow title="ふつうの行" hint="ひとこと" value="値" to="/settings" />
          <ListRow title="失敗している行" hint="色だけに頼らず言葉でも書く" tone="alert" lead="!" onClick={() => setPicked("失敗")} />
          <ListRow title="確認が要る行" tone="caution" />
        </List>
        <p className="text-xs text-zinc-500" data-testid="parts-picked" aria-live="polite">{picked && `選んだもの: ${picked}`}</p>
      </section>
      <section aria-label="板" className="space-y-2">
        <h2 className="text-[11px] font-semibold text-zinc-500">板（Sheet）</h2>
        <button type="button" className={primary} onClick={() => setSheet(true)} data-testid="parts-sheet-open">板を開く</button>
        <Sheet open={sheet} onClose={() => setSheet(false)} title="見本の板" footer={<button type="button" className={primary} onClick={() => setSheet(false)}>閉じる</button>}>
          <p className="text-[15px] leading-relaxed">下から出ます。PC では右の欄になります。</p>
        </Sheet>
      </section>
      <section aria-label="画面の作り" className="space-y-2">
        <h2 className="text-[11px] font-semibold text-zinc-500">画面の作り（利用者ごとに覚える）</h2>
        <Segmented label="エキスパートモード" testId="parts-expert" value={expert ? "on" : "off"} onChange={(v) => setExpert(v === "on")} items={[["off", "切"], ["on", "入"]]} />
        <Segmented label="移動の仕方" testId="parts-nav" value={nav} onChange={setNav} items={[["menu", "メニュー"], ["tabs", "下のタブ"]]} />
      </section>
    </div>
  );
}
