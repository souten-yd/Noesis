import { useState } from "react";
import { useShards } from "../../api/knowledge";
import { useNewsSettings, useSaveNewsSettings, type NewsRuntimeSettings } from "../../api/news";
import { platformLabel } from "../../api/link";
import { usePeer, usePeerEnabled, usePeerPair, usePeerResync, usePeerSync, usePeerUnpair, type PeerSettings } from "../../api/peer";
import { useToasts } from "../../stores";
import { Card, field, ghost, primary, ExpertBlock } from "./settingsUi";

const when = (iso: string) => (iso ? new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "まだありません");
const num = (n: number) => n.toLocaleString("ja-JP");

/** 設定 → 別の Noesis（primary）を追う。QNAP の Noesis を正本にして、この Noesis（推論 PC の開発用）が差分を写す（一方向。相手へは書かない）。
 *  普段は「つながっているか・最後の同期・遅れ・自分の取得を止めているか」だけ。写す分野・間隔・履歴・取り直しはエキスパートで開く。 */
export function PeerCard() {
  const toast = useToasts((s) => s.show);
  const q = usePeer();
  const settings = useNewsSettings();
  const save = useSaveNewsSettings();
  const pair = usePeerPair(), sync = usePeerSync(), enable = usePeerEnabled(), resync = usePeerResync(), unpair = usePeerUnpair();
  const [url, setUrl] = useState(""), [code, setCode] = useState("");
  const [confirm, setConfirm] = useState(false), [purge, setPurge] = useState(false);
  const p = q.data;
  const shards = useShards(false).data?.shards ?? [];
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const patch = (change: Partial<PeerSettings>) => {
    const cur = settings.data?.settings;
    if (!cur) return;
    const next = { ...cur, peer: { ...(cur as NewsRuntimeSettings & { peer?: PeerSettings }).peer, ...change } } as NewsRuntimeSettings;
    save.mutate(next, { onSuccess: () => void q.refetch(), onError: fail });
  };
  const ps = p?.settings;
  return (
    <Card id="peer-follow" title="別の Noesis を追う（QNAP を正本に）" hint="QNAP の Noesis（primary）の差分を、この Noesis が一方向に写します。この Noesis から相手へ書き戻すことはありません。開発用の PC で、QNAP の記事・知識・負荷を見て改善に使います。">
      {!p && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && <p className="text-xs text-red-600" role="alert">状態を読めませんでした。</p>}
      {p && !p.paired && (
        <form className="space-y-2" data-testid="peer-pair-form" onSubmit={(e) => { e.preventDefault(); pair.mutate({ url: url.trim(), code: code.trim() }, { onSuccess: () => { setCode(""); toast("つなぎました。最初の同期を始めます", "success"); sync.mutate(undefined, { onError: fail }); }, onError: fail }); }}>
          <p className="text-xs text-zinc-500">相手（QNAP）の Noesis の「ControlDeck とつなぐ」で「つなぐ番号を出す」→ 相手の URL と 6 桁の番号を入れます。</p>
          <label className="block text-xs font-medium">相手の URL<input className={`${field} mt-1 w-full`} inputMode="url" placeholder="http://相手のホスト:8790" value={url} onChange={(e) => setUrl(e.target.value)} data-testid="peer-url" /></label>
          <label className="block text-xs font-medium">つなぐ番号（6 桁）<input className={`${field} mt-1 w-full font-mono tracking-widest`} inputMode="numeric" maxLength={6} pattern="\d{6}" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} data-testid="peer-code" /></label>
          <button type="submit" className={primary} disabled={pair.isPending || !url.trim() || code.length !== 6}>{pair.isPending ? "つないでいます…" : "つなぐ"}</button>
        </form>
      )}
      {p && p.paired && ps && (
        <>
          <div className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-700" data-testid="peer-status" role="status">
            <p className="break-words font-semibold" data-testid="peer-state">{p.enabled ? "つながっています" : "止めています"} <span className="font-normal text-zinc-500">· {p.name || "この PC"} → {p.url}</span></p>
            <p className="mt-1 text-zinc-600 dark:text-zinc-300" data-testid="peer-platform">この Noesis: {platformLabel(p.my_platform) || "不明"} · 相手: {platformLabel(p.peer_platform) || "まだ分かりません（同期すると分かります）"}</p>
            <p className="num mt-1 text-zinc-500" data-testid="peer-last">最後の同期 {when(p.last_ok)}{p.running ? "（同期中…）" : ""} · 遅れ {num(p.lag.news)} 件 · 相手の鍵 <span className="font-mono">{p.peer_fingerprint}</span></p>
            <p className="num text-zinc-500">写した件数: 記事 {num(p.counts.items)} · 物 {num(p.counts.entities)} · 辺 {num(p.counts.rels)} · 文書 {num(p.counts.docs)} · 負荷の記録 {num(p.load.samples)} 点</p>
            <p className="mt-1" data-testid="peer-fetch">{p.fetch_paused ? "自分の取得（ニュース・connector）は止めています（同じ記事を 2 回取りに行きません）" : "自分の取得は続けています"}</p>
            {p.last_error && <p className="mt-1 font-medium text-amber-700 dark:text-amber-300" data-testid="peer-error">同期で失敗: {p.last_error}</p>}
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={primary} disabled={sync.isPending || p.running || !p.enabled} onClick={() => sync.mutate(undefined, { onSuccess: (r) => toast(r.busy ? "同期中です" : r.ok === false ? "一部の同期に失敗しました" : "同期しました", r.ok === false ? "error" : "success"), onError: fail })}>{sync.isPending ? "同期しています…" : "いますぐ同期"}</button>
            <button type="button" className={ghost} disabled={enable.isPending} onClick={() => enable.mutate(!p.enabled, { onError: fail })}>{p.enabled ? "止める" : "再開する"}</button>
            <button type="button" className={ghost} onClick={() => setConfirm(true)}>つなぎを解く</button>
          </div>
          <ExpertBlock testId="peer-expert">
            <div className="space-y-3 pt-2 text-xs">
              <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={ps.stop_own_fetch} onChange={(e) => patch({ stop_own_fetch: e.target.checked })} data-testid="peer-stop-fetch" />つないでいる間は自分の取得を止める（既定）</label>
              <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={ps.sync_news} onChange={(e) => patch({ sync_news: e.target.checked })} />記事・イベントを写す</label>
              <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={ps.sync_things} onChange={(e) => patch({ sync_things: e.target.checked })} />物（Things）と辺を写す</label>
              <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={ps.sync_load} onChange={(e) => patch({ sync_load: e.target.checked })} />相手の負荷の記録を写す</label>
              <label className="block font-medium">同期の間隔（分）<input type="number" min={1} max={1440} className={`${field} ml-2 w-24`} defaultValue={ps.interval_minutes} onBlur={(e) => { const v = Number(e.target.value); if (v >= 1 && v <= 1440 && v !== ps.interval_minutes) patch({ interval_minutes: v }); }} /></label>
              <div>
                <p className="font-medium">写す知識の分野（金庫の分野は、相手が許した接続だけで届きます）</p>
                <ul className="mt-1 grid gap-x-4 sm:grid-cols-2" data-testid="peer-shards">
                  {shards.map((s) => (
                    <li key={s.id}><label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={ps.shards.includes(s.id)} onChange={(e) => patch({ shards: e.target.checked ? [...ps.shards, s.id] : ps.shards.filter((x) => x !== s.id) })} />{s.label}{s.vault ? "（金庫）" : ""}</label></li>
                  ))}
                </ul>
              </div>
              <p className="num text-zinc-500">相手が許した区分: {p.sensitivities.join("・") || "public"} · 同期の所要 {p.last_seconds ?? "—"} 秒 · 位置 {num(p.cursors.news)}</p>
              {p.history.length > 0 && (
                <ul className="num space-y-0.5" data-testid="peer-history">{p.history.map((h, i) => <li key={`${h.at}${i}`} className={h.ok ? "text-zinc-500" : "font-medium text-amber-700 dark:text-amber-300"}>{when(h.at)} {h.step} {h.ok ? "" : "× "}{h.detail}</li>)}</ul>
              )}
              <button type="button" className={ghost} disabled={resync.isPending} onClick={() => resync.mutate(undefined, { onSuccess: () => toast("次の同期で全部取り直します", "success"), onError: fail })}>全部取り直す</button>
            </div>
          </ExpertBlock>
        </>
      )}
      {confirm && (
        <div role="dialog" aria-modal="true" aria-label="つなぎを解く" data-testid="peer-confirm" className="fixed inset-0 z-50 grid place-items-center bg-black/50 p-4">
          <div className="w-full max-w-sm rounded-2xl border border-zinc-200 bg-white p-4 shadow-xl dark:border-zinc-700 dark:bg-zinc-900">
            <p className="text-sm font-semibold">相手とのつなぎを解きますか</p>
            <p className="mt-2 text-xs leading-relaxed text-zinc-500">この Noesis のトークンを消します（相手側のトークンの取り消しは、相手の「ControlDeck とつなぐ」の一覧で）。知識の分野へ写した文書は残ります。</p>
            <label className="mt-2 flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" checked={purge} onChange={(e) => setPurge(e.target.checked)} />写した記事・物・負荷の記録も消す</label>
            <div className="mt-3 flex justify-end gap-2">
              <button type="button" className={ghost} onClick={() => setConfirm(false)}>やめる</button>
              <button type="button" className={primary} disabled={unpair.isPending} onClick={() => unpair.mutate(purge, { onSuccess: () => { setConfirm(false); toast("つなぎを解きました", "success"); }, onError: fail })}>解く</button>
            </div>
          </div>
        </div>
      )}
    </Card>
  );
}
