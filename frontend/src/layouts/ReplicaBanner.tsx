import { Link } from "react-router-dom";
import { useReplBanner } from "../api/replication";
import { machine } from "../features/news/ReplicationCard";

/** 写しの画面の上の細い帯（docs/REPLICATION.md 9 章）。正本のときは何も出さない（静か）。
 *  写し: 書き込みは正本へ送られる。切り替え中・書き込み停止中（正本が止めているとき）は、その旨を帯で。押すと設定の「同期」へ。 */
export function ReplicaBanner() {
  const b = useReplBanner().data;
  if (!b) return null;
  const busy = b.switching || b.phase !== "" || b.fence === "switch";
  let text = "", tone = "info" as "info" | "warn", id = "";
  if (busy) {
    id = "switching"; tone = "warn";
    text = b.role === "replica" ? `正本を切り替えています（${b.phase || "進行中"}）。書き込みが止まっています。数十秒で終わります` : `正本を切り替えています。書き込みが止まっています（読むことはできます）。数分以内に自動で戻ります`;
  } else if (b.fence === "yield") {
    id = "yield"; tone = "warn";
    text = "世代の高い正本へ合わせるため、書き込みが止まっています。相手が戻ると自動で合わせます";
  } else if (b.role === "replica") {
    id = "replica";
    text = `この機械は写しです（正本: ${machine(b.peer_platform, b.peer_name)}）。書き込みは正本へ送ります${b.pending > 0 ? `（送る待ち ${b.pending} 件）` : ""}`;
  } else return null;
  const cls = tone === "warn" ? "border-amber-500/40 bg-amber-500/10 text-amber-900 dark:text-amber-200" : "border-zinc-200/80 bg-zinc-100/80 text-zinc-700 dark:border-zinc-800/80 dark:bg-zinc-900/80 dark:text-zinc-300";
  return (
    <Link to="/settings/peer" role="status" data-testid="replica-banner" data-state={id} className={`flex min-h-8 shrink-0 items-center gap-2 border-b px-3 py-1 text-xs leading-snug md:px-7 ${cls}`}>
      <span aria-hidden className="h-2 w-2 shrink-0 rounded-full bg-current opacity-70" />
      <span className="min-w-0 flex-1 break-words">{text}</span>
    </Link>
  );
}
