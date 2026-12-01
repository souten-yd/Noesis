import { useState } from "react";
import { platformLabel } from "../../api/link";
import { usePeer } from "../../api/peer";
import { useOutbox, useOutboxDismiss, useReplDismissNotice, useReplSettings, useReplState, useReplSwitch, type ReplReport, type ReplRole, type ReplState } from "../../api/replication";
import { useToasts } from "../../stores";
import { Card, field, ghost, primary, ExpertBlock } from "./settingsUi";

const when = (iso: string | undefined | null) => (iso ? new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "まだありません");
const num = (n: number) => n.toLocaleString("ja-JP");
const ROLE: Record<ReplRole, string> = { primary: "正本", replica: "写し", none: "独立" };
/** 「QNAP『名前』」「Linux『名前』」。種類が分からなければ名前だけ。 */
export const machine = (platform: string | undefined, name: string | undefined) => [platformLabel(platform), name ? `「${name}」` : ""].filter(Boolean).join("") || "相手";
const minutes = (sec: number) => (sec < 90 ? `${Math.max(1, Math.round(sec))} 秒` : `${Math.round(sec / 60)} 分`);
const sum = (r: Record<string, number> | undefined) => Object.values(r ?? {}).reduce((a, b) => a + b, 0);

/** 何が起きるかの 1 行（確認の板）。 */
function explain(s: ReplState, me: string, other: string): string {
  return s.role === "replica"
    ? `${me}が正本になり、${other}は写しになります。切り替えの間（通常は数十秒）は、${other}が書き込みを止めます。データは失われません。途中で止まったら、元の正本が自動で再開します。`
    : `${other}が正本になり、${me}は写しになります。切り替えの間（通常は数十秒）は、この機械が書き込みを止めます。データは失われません。途中で止まったら、この機械が自動で再開します。`;
}

function Report({ r }: { r: ReplReport }) {
  const nm = r.not_merged ?? {};
  return (
    <p className="num text-zinc-500" data-testid="repl-report">
      足した {num(sum(r.added))} 件・重複で捨てた {num(sum(r.duplicate))} 件・足せなかった {num(sum(r.unresolved))} 件・
      <span className={sum(nm) > 0 ? "font-medium text-amber-700 dark:text-amber-300" : ""}>足さなかった（足さない種類の変更） {num(sum(nm))} 件</span>
      {sum(nm) > 0 && <span>（{Object.entries(nm).map(([k, v]) => `${k} ${v}`).join("・")}）</span>}
      {(r.config_conflicts?.length ?? 0) > 0 && <span>・設定の食い違い（勝った側を採用）: {r.config_conflicts!.join("・")}</span>}
    </p>
  );
}

/** 設定 → 同期。この機械と相手の役割（正本・写し）・届いているか・遅れ・正本へ送る待ち・最後の同期を 1 枚で。「いま切り替える」は確認つき。
 *  好みの正本・自動の昇格までの時間は普段の欄、世代・cluster_id・seq・floor・送り箱の失敗・突き合わせの結果はエキスパートだけ（AGENTS.md の UI の決まり）。
 *  切り替え・昇格・突き合わせはすべて自動なので、利用者が必ず触る欄ではない。何も問題が無いときは静か。 */
export function ReplicationCard() {
  const toast = useToasts((s) => s.show);
  const q = useReplState();
  const peerQ = usePeer();
  const sw = useReplSwitch(), set = useReplSettings(), dismiss = useReplDismissNotice(), dismissOp = useOutboxDismiss();
  const [confirm, setConfirm] = useState(false);
  const s = q.data;
  const p = peerQ.data;
  const outbox = useOutbox(!!s && s.role === "replica" && (s.me.outbox.failed > 0 || s.me.outbox.pending > 0));
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  if (!s) return <Card id="replication-sync" title="同期（正本と写し）">{q.isError ? <p className="text-xs text-red-600" role="alert">状態を読めませんでした。</p> : <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}</Card>;
  if (s.role === "none") return null;      // まだつないでいない（つなぐ欄は下の PeerCard）

  const other = s.peer;
  const me = machine(s.me.platform, s.me.name);
  const otherName = machine(other?.platform || p?.peer_platform, other?.name || p?.name);
  const reachable = !!other && s.unreachable_seconds === 0;
  const myRole = s.role;
  const otherRole: ReplRole | null = other?.role ?? null;
  const rep = p?.replication;
  const lagRows = s.role === "replica" ? (p?.lag.news ?? 0) : Math.max(0, s.me.latest - (other?.applied_seq ?? s.me.latest));
  const lagSec = s.role === "replica" && lagRows > 0 && rep?.caught_up_at ? Math.max(0, (Date.now() - new Date(rep.caught_up_at).getTime()) / 1000) : 0;
  const stopped = s.fence?.kind === "yield" ? "相手の正本へ合わせるため" : s.fence ? "切り替えのため" : "";
  const busy = s.switching || !!s.switch.phase || s.fence?.kind === "switch";
  const canSwitch = reachable && !busy && (s.role === "primary" || s.me.applied_seq !== null) && otherRole !== null && otherRole !== myRole;
  const notices = s.attention.filter((t) => !(s.unreachable_seconds > 0 && t.startsWith("正本の Noesis に")));      // 届かない旨は上の要約に出している
  const row = (title: string, name: string, role: ReplRole | null, ok: boolean | null, testId: string) => (
    <li className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid={testId}>
      <span className="w-14 shrink-0 text-[11px] text-zinc-500">{title}</span>
      <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${role === "primary" ? "bg-accent-600/10 text-accent-700 dark:text-accent-300" : "bg-zinc-200/70 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"}`} data-testid={`${testId}-role`}>{role ? ROLE[role] : "不明"}</span>
      <span className="min-w-0 break-words text-xs font-medium">{name}</span>
      {ok !== null && <span className={`ml-auto shrink-0 text-xs ${ok ? "text-zinc-500" : "font-semibold text-red-600 dark:text-red-400"}`} data-testid={`${testId}-reach`}>{ok ? "届いています" : "届いていません"}</span>}
    </li>
  );
  return (
    <Card id="replication-sync" title="同期（正本と写し）" hint="正本が取得・分析をして、写しが同じデータを受け取ります。役割の切り替え・落ちたときの昇格・戻ったときの突き合わせは自動です。">
      <ul className="space-y-2" data-testid="repl-machines">
        {row("この機械", me, myRole, null, "repl-me")}
        {row("相手", otherName, otherRole, reachable, "repl-peer")}
      </ul>
      <div className="rounded-xl bg-zinc-100/70 p-3 text-xs dark:bg-zinc-800/50" data-testid="repl-summary" role="status">
        {s.role === "replica" ? (
          <>
            <p className="num" data-testid="repl-lag">遅れ {num(lagRows)} 件{lagRows > 0 && lagSec > 0 ? `（約 ${minutes(lagSec)}）` : ""}{lagRows === 0 && reachable ? "（追いついています）" : ""}</p>
            <p className="num mt-1" data-testid="repl-outbox">正本へ送る待ち {num(s.me.outbox.pending)} 件{s.me.outbox.pending > 0 && s.me.outbox.oldest_at ? `（いちばん古い ${when(s.me.outbox.oldest_at)}）` : ""}</p>
            <p className="num mt-1 text-zinc-500" data-testid="repl-last">最後に同期した時刻 {when(rep?.caught_up_at || p?.last_ok)}</p>
          </>
        ) : (
          <>
            <p className="num" data-testid="repl-lag">{other ? `写しの遅れ ${num(lagRows)} 件` : "写しの状態はまだ分かりません"}</p>
            <p className="num mt-1 text-zinc-500" data-testid="repl-last">相手を最後に確かめた時刻 {when(other?.at)}</p>
          </>
        )}
        {!reachable && <p className="mt-1 font-medium text-amber-700 dark:text-amber-300" data-testid="repl-unreachable">相手に届いていません{s.unreachable_seconds > 0 ? `（${minutes(s.unreachable_seconds)}）` : ""}。{s.role === "replica" ? `届かない状態が ${Math.round(s.promote_seconds / 60)} 分続くと、この機械が自動で正本になります。` : "相手が戻れば自動で追いつきます。"}</p>}
      </div>

      {(busy || stopped) && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs" role="status" data-testid="repl-progress">
          <p className="font-semibold text-amber-800 dark:text-amber-300">{busy ? "切り替えています" : "書き込みを止めています"}</p>
          <p className="mt-1">{s.switch.phase || (s.fence?.kind === "yield" ? "世代の高い相手の正本へ合わせています。相手が戻ると自動で合わせます。" : "正本の切り替えの途中です。")}</p>
          <p className="mt-1 text-zinc-600 dark:text-zinc-300">書き込みが止まっています（読むことはできます）。{s.fence?.kind === "switch" ? "数分以内に自動で戻ります。" : ""}</p>
        </div>
      )}
      {s.switch.error && !busy && <p className="text-xs font-medium text-red-700 dark:text-red-300" role="alert" data-testid="repl-switch-error">前回の切り替えが止まりました: {s.switch.error}</p>}

      {notices.length > 0 && (
        <ul className="space-y-2" data-testid="repl-notices">
          {notices.map((t, i) => (
            <li key={`${i}-${t}`} className="flex min-w-0 flex-wrap items-start gap-2 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs" data-testid="repl-notice">
              <span className="min-w-0 flex-1 break-words">{t}</span>
              {s.notice && t === s.notice.text && <button type="button" className={ghost} disabled={dismiss.isPending} onClick={() => dismiss.mutate(undefined, { onError: fail })} data-testid="repl-notice-dismiss">既読にする</button>}
            </li>
          ))}
        </ul>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={primary} disabled={!canSwitch || sw.isPending} onClick={() => setConfirm(true)} data-testid="repl-switch">{busy ? "切り替えています…" : "いま切り替える"}</button>
        {!canSwitch && !busy && <span className="text-xs text-zinc-500">{!reachable ? "相手に届いていないため、切り替えられません" : s.role === "replica" && s.me.applied_seq === null ? "最初の取り直しが済むと切り替えられます" : ""}</span>}
      </div>

      <fieldset className="space-y-1 text-xs">
        <legend className="font-medium">普段の正本</legend>
        <div className="flex flex-wrap gap-x-4" role="radiogroup" aria-label="普段の正本" data-testid="repl-preferred">
          {([["auto", "自動（QNAP）"], ["self", "この機械"], ["peer", "相手"]] as const).map(([v, label]) => {
            const cur = !s.preferred ? "auto" : s.i_am_preferred ? "self" : "peer";
            return (
              <label key={v} className="flex min-h-11 items-center gap-2"><input type="radio" name="repl-pref" checked={cur === v} disabled={set.isPending || (v === "peer" && !other)} onChange={() => set.mutate({ preferred: v }, { onError: fail })} />{label}</label>
            );
          })}
        </div>
        <p className="text-zinc-500">落ちて役割が替わっても、普段の正本が戻って追いつくと、自動でそこへ戻します。</p>
      </fieldset>
      <label className="block text-xs font-medium">自動で正本になるまで届かない時間（分）
        <input type="number" min={3} max={1440} className={`${field} ml-2 w-24`} defaultValue={Math.round(s.promote_seconds / 60)} key={s.promote_seconds} data-testid="repl-promote-minutes"
          onBlur={(e) => { const v = Number(e.target.value); if (v >= 3 && v <= 1440 && v !== Math.round(s.promote_seconds / 60)) set.mutate({ promote_minutes: v }, { onError: fail }); }} />
      </label>

      <ExpertBlock testId="repl-expert">
        <div className="space-y-3 text-xs" data-testid="repl-expert-body">
          <dl className="num grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
            <dt className="text-zinc-500">世代（epoch）</dt><dd data-testid="repl-epoch">{s.epoch}</dd>
            <dt className="text-zinc-500">cluster_id</dt><dd className="break-all font-mono">{s.me.cluster_id || "—"}</dd>
            <dt className="text-zinc-500">seq（最新）</dt><dd>{num(s.me.latest)}</dd>
            <dt className="text-zinc-500">取り込み済み</dt><dd>{s.me.applied_seq === null ? "—" : num(s.me.applied_seq)}</dd>
            <dt className="text-zinc-500">floor</dt><dd>{num(s.me.floor)}</dd>
            <dt className="text-zinc-500">fence</dt><dd data-testid="repl-fence">{s.fence ? `${s.fence.kind === "yield" ? "止まったまま（突き合わせ）" : "切り替えの止め"}${s.fence.until ? `（${when(new Date(s.fence.until * 1000).toISOString())} まで）` : ""}` : "なし"}</dd>
            <dt className="text-zinc-500">相手の世代</dt><dd>{other?.epoch ?? "—"}</dd>
            <dt className="text-zinc-500">昇格した時刻</dt><dd>{s.promoted_at ? when(s.promoted_at) : "—"}</dd>
            <dt className="text-zinc-500">版</dt><dd>{s.me.version}{other?.version ? `（相手 ${other.version}）` : ""}</dd>
          </dl>
          {s.peer_error && <p className="text-amber-700 dark:text-amber-300">相手への最後のエラー: {s.peer_error}</p>}
          <div data-testid="repl-outbox-expert">
            <p className="font-medium">正本へ送る操作の箱</p>
            <p className="num text-zinc-500">送る待ち {num(s.me.outbox.pending)} 件・送れなかった {num(s.me.outbox.failed)} 件{s.me.outbox.last_error ? ` · 最後の失敗: ${s.me.outbox.last_error}` : ""}</p>
            {(outbox.data?.ops ?? []).filter((o) => o.state === "failed").map((o) => (
              <div key={o.id} className="mt-1 flex min-w-0 flex-wrap items-start gap-2 rounded-lg border border-red-500/30 p-2" data-testid="repl-failed-op">
                <span className="min-w-0 flex-1 break-words">{o.kind}（{o.username}・{when(o.failed_at || o.at)}）{o.detail ? `: ${o.detail}` : ""}</span>
                <button type="button" className={ghost} onClick={() => dismissOp.mutate(o.id, { onError: fail })}>確かめた・消す</button>
              </div>
            ))}
          </div>
          <div data-testid="repl-merge">
            <p className="font-medium">突き合わせの結果</p>
            {s.last ? (
              <>
                <p className="text-zinc-500">{when(s.last.at)} {s.last.result ?? (s.last.kind === "promote" ? `正本へ昇格しました（${s.last.reason ?? ""}・世代 ${s.last.epoch ?? ""}）` : s.last.kind)}</p>
                {s.last.report && <Report r={s.last.report} />}
              </>
            ) : <p className="text-zinc-500">まだありません</p>}
            {s.diverged.length > 0 && (
              <ul className="num mt-1 space-y-0.5" data-testid="repl-diverged">
                {s.diverged.map((d) => <li key={d.name} className="break-all">前のデータの置き場 <span className="font-mono">{d.path}</span>（{when(d.at)} に退避・{when(d.expires)} に消えます）</li>)}
              </ul>
            )}
          </div>
        </div>
      </ExpertBlock>

      {confirm && (
        <div role="dialog" aria-modal="true" aria-label="正本を切り替える" data-testid="repl-confirm" className="fixed inset-0 z-50 grid place-items-center bg-black/50 p-4">
          <div className="w-full max-w-sm rounded-2xl border border-zinc-200 bg-white p-4 shadow-xl dark:border-zinc-700 dark:bg-zinc-900">
            <p className="text-sm font-semibold">{s.role === "replica" ? "この機械を正本にしますか" : "相手を正本にしますか"}</p>
            <p className="mt-2 text-xs leading-relaxed text-zinc-500" data-testid="repl-confirm-text">{explain(s, `この機械（${me}）`, `相手（${otherName}）`)}</p>
            <div className="mt-3 flex justify-end gap-2">
              <button type="button" className={ghost} onClick={() => setConfirm(false)}>やめる</button>
              <button type="button" className={primary} disabled={sw.isPending} onClick={() => sw.mutate(undefined, { onSuccess: () => { setConfirm(false); toast("切り替えを始めました", "success"); }, onError: (e) => { setConfirm(false); fail(e); } })} data-testid="repl-confirm-go">切り替える</button>
            </div>
          </div>
        </div>
      )}
    </Card>
  );
}
