import type { ReactNode } from "react";
import { ArchiveCard, ChannelsCard, DisplayCard, HubCard, TasteCard } from "../news/NewsSettings";
import { NewsRuntimeCards } from "../news/NewsRuntimeSettings";
import { KnowledgeCard } from "../news/KnowledgeCard";
import { LinkCard } from "../news/LinkCard";
import { PeerCard } from "../news/PeerCard";
import { ReplicationCard } from "../news/ReplicationCard";
import { QnapMachineCard } from "../news/QnapMachineCard";
import { QnapBenchCard } from "../news/QnapBenchCard";
import { TranslateCard } from "../news/TranslateCard";
import { UpdateCard } from "../news/UpdateCard";
import { MigrationCard } from "../news/MigrationCard";
import { BackupCard } from "../news/BackupCard";
import { AiPage } from "./AiCard";
import { LookGroup, ShellCard } from "../ui/ShellSettings";

/** 設定の項目（docs/UI-REDESIGN.md 3.6）。id は道（/settings/<id>）。to があれば別のページへ行く行（取得先の管理・診断）。
 *  expert の項目は、エキスパートモードが入のときだけ一覧に出す。ただし道を直接開けば、切のままでも中身は見える（要対応から来るため）。 */
export interface SettingItem {
  id: string; title: string; hint?: string; group: string; expert?: boolean;
  /** 項目の画面の中身。カードの中の testid・文言は変えない */
  render?: () => ReactNode;
  /** この項目を開く別のページ */
  to?: string;
}

/** まとまり（用事で分ける）。エキスパートの行は、それぞれのまとまりの中に入のときだけ出る。 */
export const GROUPS: { id: string; title: string }[] = [
  { id: "read", title: "読む" },
  { id: "ai", title: "AI" },
  { id: "connect", title: "つなぐ" },
  { id: "time", title: "時間と保存" },
  { id: "app", title: "このアプリ" },
];

const runtime = (...ids: string[]) => () => <NewsRuntimeCards show={ids} />;

export const ITEMS: SettingItem[] = [
  { id: "channels", title: "分野", hint: "トップのカードと新着の分け方", group: "read", render: () => <ChannelsCard /> },
  { id: "sources", title: "取得先", hint: "一覧・通信確認・追加と削除", group: "read", to: "/sources" },
  { id: "taste", title: "好み", hint: "出さない語・出どころ", group: "read", render: () => <TasteCard /> },
  { id: "translate", title: "翻訳", hint: "英語の記事を日本語に", group: "read", render: () => <TranslateCard /> },
  { id: "display", title: "表示", hint: "色・動き・文字・密度・移動の仕方", group: "read", render: () => <><LookGroup /><ShellCard /><DisplayCard /></> },
  // AI（入切・行き先・モデル・鍵・細かい値は 1 画面）
  { id: "ai", title: "AI", hint: "使う AI・作業ごとの入と切・鍵・上限", group: "ai", render: () => <AiPage /> },
  { id: "link", title: "AONEXIS", hint: "重い分析を任せる PC", group: "connect", render: () => <LinkCard /> },
  { id: "peer", title: "同期（QNAP の Noesis）", hint: "正本と写し・切り替え", group: "connect", render: () => <><ReplicationCard /><PeerCard /></> },
  { id: "listen", title: "待ち受け", hint: "ほかの機器からの接続を受ける場所", group: "connect", expert: true, render: () => <HubCard /> },
  { id: "qnap", title: "QNAP の機械", hint: "更新・ベンチマーク", group: "connect", expert: true, render: () => <><QnapMachineCard /><QnapBenchCard /></> },
  { id: "rest", title: "動く時間", hint: "取得しない時間帯・まとめの時刻・ディスクを休ませる時間", group: "time", render: runtime("news-quiet", "news-digest", "news-rest") },
  { id: "archive", title: "保存", hint: "残す件数・書き出し・まとめ書き", group: "time", render: () => <><ArchiveCard /><NewsRuntimeCards show={["news-storage"]} /></> },
  { id: "backup", title: "バックアップ", hint: "別のディスクへの世代の控え・戻す", group: "time", render: () => <BackupCard /> },
  { id: "shards", title: "知識の置き場の分け方", hint: "資料を分けて置く・開き方", group: "time", expert: true, render: () => <KnowledgeCard /> },
  { id: "migration", title: "データの移行", group: "time", expert: true, render: () => <MigrationCard /> },
  { id: "update", title: "更新", group: "app", render: () => <UpdateCard /> },
  { id: "diagnostics", title: "診断", hint: "取得・AI・保存・機械の状態・負荷の記録", group: "app", to: "/diagnostics" },
  { id: "map", title: "地図に出す数の上限", hint: "知識の地図の点と線", group: "app", expert: true, render: runtime("news-map") },
];

/** 前の道（/settings/<前の id>）→ 今の場所。まとめた項目・別の画面へ移した項目・消した項目の道は、ここで近い場所へ着く。 */
export const MOVED: Record<string, string> = {
  key: "/settings/ai#news-key", llm: "/settings/ai#news-llm", budget: "/settings/ai#news-budget",
  analysis: "/settings/ai#news-analysis", measure: "/settings/ai#news-measure", assistant: "/settings/ai",
  schedule: "/sources?tab=schedule", body: "/sources?tab=body", kinds: "/sources?tab=kinds", connectors: "/sources?tab=connector",
  sources: "/sources", diagnostics: "/diagnostics",
};
export const itemById = (id: string | undefined) => ITEMS.find((i) => i.id === id && i.render);
/** 項目の画面の道 */
export const itemPath = (i: SettingItem) => i.to ?? `/settings/${i.id}`;
