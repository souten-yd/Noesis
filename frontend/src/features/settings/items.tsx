import type { ReactNode } from "react";
import { ArchiveCard, ChannelsCard, DisplayCard, HubCard, TasteCard } from "../news/NewsSettings";
import { NewsRuntimeCards } from "../news/NewsRuntimeSettings";
import { NewsSourcesSettings } from "../news/NewsSourcesSettings";
import { KnowledgeCard } from "../news/KnowledgeCard";
import { LinkCard } from "../news/LinkCard";
import { PeerCard } from "../news/PeerCard";
import { ReplicationCard } from "../news/ReplicationCard";
import { QnapMachineCard } from "../news/QnapMachineCard";
import { QnapBenchCard } from "../news/QnapBenchCard";
import { TranslateCard } from "../news/TranslateCard";
import { UpdateCard } from "../news/UpdateCard";
import { MigrationCard } from "../news/MigrationCard";
import { AiCard } from "./AiCard";
import { ShellCard } from "../ui/ShellSettings";

/** 設定の項目（docs/UI-REDESIGN.md 3.6）。id は道（/settings/<id>）。to があれば別のページへ行く行（取得先の管理・診断など）。
 *  render が無い行は、設定の一覧の中だけの行（色・動きを減らす）か、準備中の行。
 *  expert の項目は、エキスパートモードが入のときだけ一覧に出す。ただし道を直接開けば、切のままでも中身は見える（要対応から来るため）。 */
export interface SettingItem {
  id: string; title: string; hint?: string; group: string; expert?: boolean;
  /** 項目の画面の中身。カードの中の testid・文言は変えない */
  render?: () => ReactNode;
  /** この項目を開く別のページ */
  to?: string;
}

/** まとまりの順番と見出し。普段のまとまり（5 つ。中にエキスパートの行があれば、入のときだけ出す）→ エキスパートのまとまり（3 つ） */
export const GROUPS: { id: string; title: string; expert?: boolean }[] = [
  { id: "read", title: "読むもの" },
  { id: "ai", title: "AI" },
  { id: "connect", title: "つなぐ" },
  { id: "app", title: "アプリ" },
  { id: "collect", title: "集める", expert: true },
  { id: "store", title: "ためる", expert: true },
  { id: "inspect", title: "調べる", expert: true },
];

const runtime = (...ids: string[]) => () => <NewsRuntimeCards show={ids} />;

export const ITEMS: SettingItem[] = [
  // 表示（色・動きを減らす は一覧の中の行。ここは文字の大きさ・密度・移動の仕方）
  { id: "display", title: "文字の大きさ", hint: "密度・移動の仕方・デザイン", group: "display", render: () => <><ShellCard /><DisplayCard /></> },
  // 読むもの
  { id: "channels", title: "分野", hint: "トップのカードと新着の分け方", group: "read", render: () => <ChannelsCard /> },
  { id: "sources", title: "取得先", hint: "一覧・通信確認・追加と削除", group: "read", to: "/sources" },
  { id: "taste", title: "好み", hint: "出さない語・出どころ", group: "read", render: () => <TasteCard /> },
  { id: "translate", title: "翻訳", hint: "英語の記事を日本語に", group: "read", render: () => <TranslateCard /> },
  // AI（入切・行き先・鍵は 1 画面。細かい値だけエキスパート）
  { id: "ai", title: "AI", hint: "使う AI・作業ごとの入と切・鍵", group: "ai", render: () => <><AiCard /><NewsRuntimeCards show={["news-key"]} /></> },
  { id: "llm", title: "AI の細かい設定", hint: "用途ごとのモデル・上限・ゲートウェイ", group: "ai", expert: true, render: runtime("news-llm", "news-gateway", "news-budget", "news-analysis") },
  // つなぐ
  { id: "link", title: "ControlDeck", hint: "重い分析を任せる PC", group: "connect", render: () => <LinkCard /> },
  { id: "peer", title: "同期（QNAP の Noesis）", hint: "正本と写し・切り替え", group: "connect", render: () => <><ReplicationCard /><PeerCard /></> },
  { id: "assistant", title: "アシスタント", hint: "QNAP の小さな AI・記憶", group: "connect" },
  // アプリ
  { id: "update", title: "更新", group: "app", render: () => <UpdateCard /> },
  // エキスパート: 集める
  { id: "schedule", title: "更新のタイミング", group: "collect", expert: true, render: runtime("news-update") },
  { id: "rest", title: "お休みの時間", group: "collect", expert: true, render: runtime("news-rest") },
  { id: "body", title: "本文の取り出し", group: "collect", expert: true, render: runtime("news-body") },
  { id: "kinds", title: "取得する種類", hint: "種類ごとの入・切", group: "collect", expert: true, render: () => <NewsSourcesSettings /> },
  { id: "connectors", title: "つなぎ口（コネクタ）", group: "collect", expert: true, to: "/sources?tab=connector" },
  // エキスパート: ためる
  { id: "archive", title: "アーカイブ", group: "store", expert: true, render: () => <ArchiveCard /> },
  { id: "shards", title: "知識の分野", group: "store", expert: true, render: () => <KnowledgeCard /> },
  { id: "measure", title: "測定値", hint: "数値の取り出し・比較と物のカードの読む元", group: "store", expert: true, render: runtime("news-measure") },
  { id: "migration", title: "データの移行", group: "store", expert: true, render: () => <MigrationCard /> },
  { id: "listen", title: "待ち受け", group: "store", expert: true, render: () => <HubCard /> },
  // エキスパート: 調べる
  { id: "diagnostics", title: "診断", hint: "取得・AI・保存・機械の状態・負荷の記録", group: "inspect", expert: true, to: "/diagnostics" },
  { id: "qnap", title: "QNAP の機械", hint: "更新・ベンチマーク", group: "inspect", expert: true, render: () => <><QnapMachineCard /><QnapBenchCard /></> },
  { id: "map", title: "地図の上限", group: "inspect", expert: true, render: runtime("news-map") },
];

/** まとめた項目の前の道 → 今の項目 */
export const MOVED: Record<string, string> = { key: "ai", budget: "llm", analysis: "llm" };
export const itemById = (id: string | undefined) => ITEMS.find((i) => i.id === id && i.render);
/** 項目の画面の道 */
export const itemPath = (i: SettingItem) => i.to ?? `/settings/${i.id}`;
