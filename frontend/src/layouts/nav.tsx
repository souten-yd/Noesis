import type { ReactNode } from "react";

/** 行き先と、まとめた行き先の中の切り替え（docs/UI-REDESIGN.md 2.1）。道（URL）は変えない。
 *  5 つ（今週・探す・知識・動き・設定）。 */
const icon = (path: ReactNode) => (
  <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{path}</svg>
);
export const IconSettings = () => ICONS.settings;
export const IconMenu = () => icon(<><path d="M4 6h16" /><path d="M4 12h16" /><path d="M4 18h16" /></>);

const ICONS = {
  find: icon(<><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></>),
  week: icon(<><path d="M4 5h13a2 2 0 0 1 2 2v12H6a2 2 0 0 1-2-2z" /><path d="M8 9h7" /><path d="M8 13h7" /></>),
  knowledge: icon(<><circle cx="5" cy="12" r="2.5" /><circle cx="19" cy="5" r="2.5" /><circle cx="19" cy="19" r="2.5" /><path d="M7.3 11l9.4-4.9M7.3 13l9.4 4.9" /></>),
  motion: icon(<><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z" /><circle cx="12" cy="12" r="3" /></>),
  settings: icon(<><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1" /></>),
};

/** まとめた行き先の中の 1 つ。max はページの幅と同じにする（PC の 2 段組み .pc-cols のページは、主の領域が 960px 以上で 72rem）。
 * match はこの項目が選ばれている道の前置き（/map は /map・/map/…）。max はページの幅（切り替えの並びを揃える）。 */
export interface SectionItem { to: string; label: string; match: string[]; max: string }
export interface Destination { id: string; to: string; label: string; icon: ReactNode; /** この行き先に属する道 */ owns: string[]; sections?: SectionItem[] }

export const DESTINATIONS: Destination[] = [
  { id: "week", to: "/", label: "今週", icon: ICONS.week, owns: ["/"] },
  { id: "find", to: "/find", label: "探す", icon: ICONS.find, owns: ["/find"] },
  {
    id: "knowledge", to: "/map", label: "知識", icon: ICONS.knowledge, owns: ["/map", "/entities", "/events", "/moc"],
    sections: [
      { to: "/map", label: "地図", match: ["/map"], max: "max-w-5xl" },
      { to: "/entities", label: "物", match: ["/entities"], max: "max-w-4xl" },
      { to: "/events", label: "出来事", match: ["/events"], max: "max-w-3xl" },
      { to: "/moc", label: "主題の入口", match: ["/moc"], max: "max-w-3xl @min-[960px]:max-w-6xl" },
    ],
  },
  {
    id: "motion", to: "/watch", label: "動き", icon: ICONS.motion, owns: ["/watch", "/analytics", "/board"],
    sections: [
      { to: "/watch", label: "見張り", match: ["/watch"], max: "max-w-3xl" },
      { to: "/analytics", label: "話題の動き", match: ["/analytics"], max: "max-w-[1400px]" },
      { to: "/board", label: "掲示板", match: ["/board"], max: "max-w-3xl @min-[960px]:max-w-6xl" },
    ],
  },
  {
    id: "settings", to: "/settings", label: "設定", icon: ICONS.settings, owns: ["/settings", "/sources", "/diagnostics", "/pitfalls", "/skills"],
    sections: [
      { to: "/settings", label: "設定", match: ["/settings"], max: "max-w-3xl @min-[960px]:max-w-6xl" },
      { to: "/sources", label: "取得先の管理", match: ["/sources"], max: "max-w-6xl" },
      { to: "/diagnostics", label: "診断", match: ["/diagnostics"], max: "max-w-3xl @min-[960px]:max-w-6xl" },
      { to: "/pitfalls", label: "つまずき", match: ["/pitfalls"], max: "max-w-3xl @min-[960px]:max-w-5xl" },
      { to: "/skills", label: "スキル", match: ["/skills"], max: "max-w-3xl @min-[960px]:max-w-5xl" },
    ],
  },
];

const under = (path: string, base: string) => base === "/" ? path === "/" : path === base || path.startsWith(`${base}/`);

/** いまの道が属する行き先（知らない道は今週）。 */
export function destinationOf(path: string): Destination {
  return DESTINATIONS.find((d) => d.id !== "week" && d.owns.some((o) => under(path, o))) ?? DESTINATIONS[0];
}
export function sectionOf(path: string): SectionItem | undefined {
  return destinationOf(path).sections?.find((s) => s.match.some((m) => under(path, m)));
}
