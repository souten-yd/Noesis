import { useDiagNotice } from "../../api/diag";
import { useLink } from "../../api/link";
import { useMigration } from "../../api/migration";
import { useNewsSources } from "../../api/news";
import { useUpdateNotice } from "../../api/update";

/** 要対応の 1 件。level: error＝失敗・止まっている（赤）、warn＝承認待ち・もうすぐ上限（橙）、info＝知らせ（青）。 */
export interface AttentionItem { id: string; level: "error" | "warn" | "info"; title: string; hint?: string; to: string }

/** 診断の知らせ（backend の diagnostics.problems）の area → 開く画面。直せる画面があればそこへ、原因を見るだけのものは診断。 */
export const AREA_TO: Record<string, string> = { fetch: "/sources", connectors: "/sources?tab=connector", funnel: "/sources", update: "/settings/update", peer: "/settings/peer", board: "/board",
  llm: "/settings/ai", backup: "/settings/backup", translate: "/settings/translate", qnap: "/settings/qnap" };

/** 要対応を集める所は 1 つ（docs/UI-REDESIGN.md 2.4）。新しい API は作らず、画面がすでに読んでいる query を集める（同じ query は共有される）。
 *  失敗・止まっている取得先・AI の上限や鍵や成功率・つなぎ（別の Noesis・QNAP・ControlDeck）の失敗は、backend が diagnostics.problems に判定済みなので、
 *  それをそのまま使う（しきい値をここで二重に持たない）。読むのは 60 秒覚える軽い /diagnostics/notice の items だけ（全部の画面で開くので、
 *  重くて管理者だけの /diagnostics は読まない。サーバの負荷を増やさない・QNAP の読み書きを最小に）。
 *  足りない分だけここで足す: いま取得していない取得先・つなぐ相手の承認待ち・移行の途中・新しい版。エキスパートが切でも出す。
 *  TODO: 「つなぎの承認待ち」は、相手から来た承認の依頼を返す API がまだ無い。いまは「つなぐ番号を出している間」を承認待ちとして数える。 */
export function useAttention(): { items: AttentionItem[]; count: number; level: AttentionItem["level"] | null } {
  const notice = useDiagNotice().data;
  const update = useUpdateNotice().data;
  const sources = useNewsSources().data?.sources;
  const link = useLink(false).data;
  const migration = useMigration().data;
  const items: AttentionItem[] = [];

  if (notice?.items?.length) notice.items.forEach((p, i) => items.push({ id: `diag-${p.area}-${i}`, level: p.level === "error" ? "error" : "warn", title: p.text, to: AREA_TO[p.area] ?? "/diagnostics" }));
  else if (notice?.message) items.push({ id: "diag", level: notice.level === "error" ? "error" : "warn", title: notice.message, hint: "診断で原因を見る", to: "/diagnostics" });
  const skipped = (sources ?? []).filter((s) => s.skipped);
  if (skipped.length) items.push({ id: "sources-skipped", level: "warn", title: `いま取得していない取得先が ${skipped.length} 件あります`, hint: skipped.slice(0, 2).map((s) => `${s.label}: ${s.skipped}`).join(" / "), to: "/sources" });
  if (link?.pairing) items.push({ id: "link-pairing", level: "warn", title: "つなぐ相手の承認を待っています", hint: "番号を出しています。相手の機器で入れてください", to: "/settings/link" });
  if (migration?.pending) items.push({ id: "migration-pending", level: "warn", title: "データの移行が途中です", hint: "再起動すると適用されます", to: "/settings/migration" });
  else if (migration?.last && !migration.last.ok) items.push({ id: "migration-failed", level: "error", title: "データの移行に失敗しました", to: "/settings/migration" });
  if (update?.message) items.push({ id: "update", level: "info", title: update.message, hint: "更新を開く", to: "/settings/update" });

  const rank = { error: 0, warn: 1, info: 2 } as const;
  items.sort((a, b) => rank[a.level] - rank[b.level]);
  return { items, count: items.filter((i) => i.level !== "info").length, level: items[0]?.level ?? null };
}
