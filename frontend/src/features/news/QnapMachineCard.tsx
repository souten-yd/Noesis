import { useState } from "react";
import { useQnap, useQnapApplyUpdate, useQnapCheckUpdate, useQnapData, useQnapEnabled, useQnapPair, useQnapSync, useQnapUnpair, useQnapUpdateInfo, type QnapUpdateInfo } from "../../api/qnap";
import { useToasts } from "../../stores";
import { Card, field, ghost, primary } from "./settingsUi";

const when = (iso: string) => (iso ? new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "まだありません");
const num = (n: number) => n.toLocaleString("ja-JP");
const gb = (n: number) => `${(n / (1 << 30)).toFixed(1)} GB`;
const BUSY = ["downloading", "verifying", "installing", "restarting", "starting"];

/** 設定 → QNAP の機械（QnapAssistant）。推論 PC から更新・負荷の計測・データの同期をする。普段は「つながっているか・QNAP の版・最後の同期」だけ。
 *  更新の確認・間隔・取り込んだデータ・履歴・つなぎを解くはエキスパートで開く。更新の実行は確認つき。 */
export function QnapMachineCard() {
  const toast = useToasts((s) => s.show);
  const q = useQnap();
  const p = q.data;
  const on = !!p?.paired;
  const pair = useQnapPair(), sync = useQnapSync(), enable = useQnapEnabled(), unpair = useQnapUnpair(), check = useQnapCheckUpdate(), apply = useQnapApplyUpdate();
  const progress = useQnapUpdateInfo(on);
  const data = useQnapData(on && !!p?.has_export);
  const [url, setUrl] = useState(""), [code, setCode] = useState("");
  const [info, setInfo] = useState<QnapUpdateInfo | null>(null);
  const [confirm, setConfirm] = useState<"update" | "unpair" | null>(null);
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const u = progress.data;
  const busy = BUSY.includes(u?.status ?? "");
  const latest = info?.latest_version;
  return (
    <Card id="qnap-machine" title="QNAP の機械（QnapAssistant）" hint="QNAP の QnapAssistant を、この PC から更新・負荷の計測・データの同期をします。QNAP の画面（更新タブ）の「ペアリング番号を出す」で 6 桁の番号を出して入れます。更新の取得先と検証は QNAP が行います（固定の GitHub の Release・SHA-256）。">
      {!p && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && <p className="text-xs text-red-600" role="alert">状態を読めませんでした。</p>}
      {p && !p.paired && (
        <form className="space-y-2" data-testid="qnap-pair-form" onSubmit={(e) => { e.preventDefault(); pair.mutate({ url: url.trim(), code: code.trim() }, { onSuccess: () => { setCode(""); toast("つなぎました。最初の同期を始めます", "success"); sync.mutate(undefined, { onError: fail }); }, onError: fail }); }}>
          <label className="block text-xs font-medium">QNAP の QnapAssistant の住所<input className={`${field} mt-1 w-full`} inputMode="url" placeholder="http://QNAP のホスト:11435" value={url} onChange={(e) => setUrl(e.target.value)} data-testid="qnap-url" /></label>
          <label className="block text-xs font-medium">ペアリング番号（6 桁）<input className={`${field} mt-1 w-full font-mono tracking-widest`} inputMode="numeric" maxLength={6} pattern="\d{6}" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} data-testid="qnap-code" /></label>
          <button type="submit" className={primary} disabled={pair.isPending || !url.trim() || code.length !== 6}>{pair.isPending ? "つないでいます…" : "つなぐ"}</button>
        </form>
      )}
      {p && p.paired && (
        <>
          <div className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-700" data-testid="qnap-status" role="status">
            <p className="break-words font-semibold" data-testid="qnap-state">{p.enabled ? "つながっています" : "止めています"} <span className="font-normal text-zinc-500">· {p.url}</span></p>
            <p className="num mt-1 text-zinc-500" data-testid="qnap-last">QNAP の版 v{u?.current_version ?? p.qnap_version ?? "?"} · 最後の同期 {when(p.last_ok)}{p.running ? "（同期中…）" : ""} · 負荷の記録 {num(p.load.samples)} 点</p>
            {busy && <p className="mt-1 font-medium text-amber-700 dark:text-amber-300" data-testid="qnap-updating">更新中: {u?.message || u?.status}（QNAP は再起動で一時的に切れます）</p>}
            {u?.status === "failed" && <p className="mt-1 font-medium text-amber-700 dark:text-amber-300" data-testid="qnap-update-failed">前回の更新は失敗しました: {u.message}（QNAP は前の版のままです）</p>}
            {p.last_error && <p className="mt-1 font-medium text-amber-700 dark:text-amber-300" data-testid="qnap-error">同期で失敗: {p.last_error}</p>}
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={primary} disabled={sync.isPending || p.running || !p.enabled} onClick={() => sync.mutate(undefined, { onSuccess: (r) => toast(r.busy ? "同期中です" : r.ok === false ? "一部の同期に失敗しました" : "同期しました", r.ok === false ? "error" : "success"), onError: fail })}>{sync.isPending ? "同期しています…" : "いますぐ同期"}</button>
            <button type="button" className={ghost} disabled={check.isPending || busy} onClick={() => check.mutate(undefined, { onSuccess: (r) => { setInfo(r); toast(r.latest_error ? `確認できませんでした: ${r.latest_error}` : r.available ? `新しい版 v${r.latest_version} があります` : "最新です", r.latest_error ? "error" : "success"); }, onError: fail })}>{check.isPending ? "確かめています…" : "更新を確かめる"}</button>
            {info?.available && latest && <button type="button" className={primary} disabled={busy || apply.isPending} onClick={() => setConfirm("update")} data-testid="qnap-update-go">v{latest} に更新する</button>}
          </div>
          {info && !info.available && !info.latest_error && <p className="text-xs text-zinc-500" data-testid="qnap-uptodate">QNAP は最新です（v{info.current_version}）。</p>}
          <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid="qnap-expert">
            <summary className="min-h-11 cursor-pointer content-center text-xs font-medium text-accent-700 dark:text-accent-300">詳細（エキスパート）</summary>
            <div className="space-y-2 pt-2 text-xs">
              <p className="num text-zinc-500">同期は {p.interval_minutes} 分ごと · 権限 {p.scopes.join("・") || "—"} · 前の版 {u?.previous_version ? `v${u.previous_version}` : "—"}</p>
              <p className="num text-zinc-500" data-testid="qnap-recorder">QNAP の記録: メモリに {num(p.recorder.pending_samples ?? 0)} 点 · まとめ書き {p.recorder.flush_minutes ?? "—"} 分ごと · ディスク {gb(p.recorder.disk_bytes ?? 0)} · 保持 {p.recorder.keep_days ?? "—"} 日・{p.recorder.max_mb ?? "—"}MB（間隔は QNAP の画面で変えます）</p>
              {data.data?.models && <p className="num text-zinc-500" data-testid="qnap-models">QNAP のモデル: {data.data.models.map((m) => `${m.name}${m.selected ? "（使用中）" : ""}`).join("・") || "なし"}（取り込み {when(data.data.fetched_at ?? "")}）</p>}
              {p.history.length > 0 && <ul className="num space-y-0.5" data-testid="qnap-history">{p.history.map((h, i) => <li key={`${h.at}${i}`} className={h.ok ? "text-zinc-500" : "font-medium text-amber-700 dark:text-amber-300"}>{when(h.at)} {h.step} {h.ok ? "" : "× "}{h.detail}</li>)}</ul>}
              <div className="flex flex-wrap gap-2">
                <button type="button" className={ghost} disabled={enable.isPending} onClick={() => enable.mutate(!p.enabled, { onError: fail })}>{p.enabled ? "同期を止める" : "同期を再開する"}</button>
                <button type="button" className={ghost} onClick={() => setConfirm("unpair")}>つなぎを解く</button>
              </div>
            </div>
          </details>
        </>
      )}
      {confirm && (
        <div role="dialog" aria-modal="true" aria-label={confirm === "update" ? "QNAP を更新" : "つなぎを解く"} data-testid="qnap-confirm" className="fixed inset-0 z-50 grid place-items-center bg-black/50 p-4">
          <div className="w-full max-w-sm rounded-2xl border border-zinc-200 bg-white p-4 shadow-xl dark:border-zinc-700 dark:bg-zinc-900">
            {confirm === "update" ? (
              <>
                <p className="text-sm font-semibold">QNAP の QnapAssistant を v{latest} に更新しますか</p>
                <p className="mt-2 text-xs leading-relaxed text-zinc-500">QNAP が GitHub の Release から取得し、SHA-256 を確かめてから入れます。確認が通らなければ何も入れません。更新の間、QNAP の AI と画面が一時的に止まります。</p>
              </>
            ) : (
              <>
                <p className="text-sm font-semibold">QNAP とのつなぎを解きますか</p>
                <p className="mt-2 text-xs leading-relaxed text-zinc-500">この PC の token と、写した負荷の記録・データを消します（QNAP 側の token の取り消しは QNAP の画面の一覧で）。</p>
              </>
            )}
            <div className="mt-3 flex justify-end gap-2">
              <button type="button" className={ghost} onClick={() => setConfirm(null)}>やめる</button>
              <button type="button" className={primary} disabled={apply.isPending || unpair.isPending} onClick={() => {
                if (confirm === "update") apply.mutate("", { onSuccess: () => { setConfirm(null); setInfo(null); toast("更新を始めました", "success"); void progress.refetch(); }, onError: (e) => { setConfirm(null); fail(e); } });
                else unpair.mutate(undefined, { onSuccess: () => { setConfirm(null); toast("つなぎを解きました", "success"); }, onError: fail });
              }}>{confirm === "update" ? "更新する" : "解く"}</button>
            </div>
          </div>
        </div>
      )}
    </Card>
  );
}
