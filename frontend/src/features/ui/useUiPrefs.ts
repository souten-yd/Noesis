import { DEFAULT_UI, useNewsPrefs, useSavePrefs, type NewsUi } from "../../api/news";

/** 画面の作り（prefs.ui）を読み書きする。利用者ごとに覚える（/news/prefs）。
 *  読み込む前は書かない（既定の display・taste で上書きしてしまわないため）。 */
function useUi(): { ui: NewsUi; set: (patch: Partial<NewsUi>) => void; ready: boolean } {
  const { data } = useNewsPrefs();
  const save = useSavePrefs();
  const ui = data?.ui ?? DEFAULT_UI;
  return { ui, ready: !!data, set: (patch) => { if (data) save.mutate({ ...data, ui: { ...ui, ...patch } }); } };
}

/** エキスパートモード（全体で 1 つ。docs/UI-REDESIGN.md 2.3）。切が既定。 */
export function useExpert(): [boolean, (on: boolean) => void] {
  const { ui, set } = useUi();
  return [ui.expert, (on) => set({ expert: on })];
}

/** 移動の仕方（menu＝メニュー＋下の入力欄・tabs＝下のタブ。docs/UI-REDESIGN.md 7 章 1）。menu が既定。 */
export function useNavStyle(): [NewsUi["nav_style"], (style: NewsUi["nav_style"]) => void] {
  const { ui, set } = useUi();
  return [ui.nav_style, (style) => set({ nav_style: style })];
}

/** エキスパートかどうかを読むだけ（保存の仕組みを持たない軽い版。記事 1 件ごとの印など、たくさん並ぶ所で使う）。 */
export function useExpertOn(): boolean {
  const { data } = useNewsPrefs();
  return (data?.ui ?? DEFAULT_UI).expert;
}
