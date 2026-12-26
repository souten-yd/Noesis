import { useState } from "react";
import { useBackup, useRestoreBackup, useRunBackup, useSaveBackup, useTestBackup, type BackupConfig, type BackupView } from "../../api/backup";
import { ErrorNote, LoadingRows } from "../../components/ui";
import { useToasts } from "../../stores";
import { Toggle } from "../models/formControls";
import { useSaveEntry } from "../settings/saveBar";
import { useExpertOn } from "../ui/useUiPrefs";
import { Card, field, ghost, ExpertBlock } from "./settingsUi";

const label = "block text-xs text-zinc-500";
const when = (iso: string) => new Date(iso).toLocaleString("ja-JP", { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const size = (n: number) => (n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(1)} GB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const reason = (e: unknown) => (e instanceof Error ? e.message : "できませんでした");

export function BackupCard() {
  const q = useBackup();
  if (q.isError) return <ErrorNote onRetry={() => void q.refetch()}>バックアップの状態を読み込めませんでした</ErrorNote>;
  if (!q.data) return <LoadingRows rows={3} />;
  return <Backup view={q.data} />;
}

function Backup({ view }: { view: BackupView }) {
  const d = view.diagnostics;
  const expert = useExpertOn();
  const toast = useToasts((s) => s.show);
  const save = useSaveBackup();
  const run = useRunBackup();
  const test = useTestBackup();
  const restore = useRestoreBackup();
  const [patch, setPatch] = useState<Partial<BackupConfig>>({});      // 触った欄だけ
  const [error, setError] = useState("");
  const [restartHint, setRestartHint] = useState("");
  const current: BackupConfig = { enabled: d.enabled, dir: view.dir, time: d.time, daily_keep: d.daily_keep, weekly_keep: d.weekly_keep, include_secrets: d.include_secrets };
  const form = { ...current, ...patch };
  const dirty = (Object.keys(patch) as (keyof BackupConfig)[]).some((k) => patch[k] !== current[k]);
  const set = (next: Partial<BackupConfig>) => setPatch((p) => ({ ...p, ...next }));
  useSaveEntry("backup", 0, {
    dirty, busy: save.isPending,
    save: async () => {
      setError("");
      try { await save.mutateAsync(patch); setPatch({}); } catch (e) { setError(reason(e)); throw e; }
    },
    reset: () => { setPatch({}); setError(""); },
  });
  const busy = run.isPending || test.isPending || restore.isPending;
  const act = <V, R>(m: { mutate: (v: V, o: { onSuccess: (r: R) => void; onError: (e: unknown) => void }) => void }, v: V, done: (r: R) => void) => {
    setError("");
    m.mutate(v, { onSuccess: done, onError: (e) => setError(reason(e)) });
  };
  const num = (v: string, low: number, high: number) => Math.max(low, Math.min(high, Math.trunc(Number(v)) || low));
  return (
    <>
      <Card id="backup-config" title="世代のバックアップ" hint="データの控えを、日ごと・週ごとに別の場所へ残します。時刻はサーバーの地域の時刻です。">
        <Toggle label="バックアップを作る" value={form.enabled} onChange={(on) => set({ enabled: on })} />
        <label className={label}>置き場（別のディスクのフォルダ。絶対パス）
          <input aria-label="バックアップの置き場" data-testid="backup-dir" value={form.dir} spellCheck={false} autoComplete="off" onChange={(e) => set({ dir: e.target.value })} className={`${field} mt-1 w-full font-mono text-xs`} /></label>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className={label}>作る時刻
            <input type="time" aria-label="バックアップの時刻" value={form.time} onChange={(e) => set({ time: e.target.value })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>日ごとに残す数
            <input type="number" min={1} max={60} aria-label="日ごとの世代の数" value={form.daily_keep} onChange={(e) => set({ daily_keep: num(e.target.value, 1, 60) })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>週ごとに残す数
            <input type="number" min={0} max={52} aria-label="週ごとの世代の数" value={form.weekly_keep} onChange={(e) => set({ weekly_keep: num(e.target.value, 0, 52) })} className={`${field} mt-1 w-full`} /></label>
        </div>
        <ExpertBlock testId="backup-expert">
          <Toggle label="鍵も控えに含める" hint="切にすると、戻したあとに鍵を入れ直します" value={form.include_secrets} onChange={(on) => set({ include_secrets: on })} />
        </ExpertBlock>
      </Card>

      <Card id="backup-state" title="最後の結果">
        <div className="space-y-1 text-xs" data-testid="backup-result" role="status">
          <p>{d.last_success ? `最後に成功: ${when(d.last_success)}${d.last_size ? `（${size(d.last_size)}${d.last_seconds != null ? `・${d.last_seconds} 秒` : ""}）` : ""}` : "まだ 1 度も成功していません"}</p>
          {d.last_ok === false && <p className="font-medium text-red-700 dark:text-red-400">直近は失敗しました{d.last_attempt ? `（${when(d.last_attempt)}）` : ""}: {d.last_error}</p>}
          <p className="text-zinc-500">戻す試験: {d.test.at ? (d.test.ok ? `${when(d.test.at)} に通りました` : `${when(d.test.at)} に失敗しました: ${d.test.error}`) : "まだ行っていません"}</p>
        </div>
        {error && <p role="alert" data-testid="backup-error" className="rounded-lg bg-red-500/10 px-3 py-2 text-xs font-medium text-red-700 dark:text-red-400">{error}</p>}
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className={ghost} disabled={busy || dirty || !view.dir} onClick={() => act(run, undefined as void, () => toast("バックアップを作りました", "success"))}>{run.isPending ? "作っています…" : "いま作る"}</button>
          <button type="button" className={ghost} disabled={busy || dirty || view.generations.length === 0} onClick={() => act(test, undefined as void, () => toast("戻す試験が通りました", "success"))}>{test.isPending ? "試しています…" : "戻す試験をする"}</button>
          {!view.dir && <span className="text-xs text-zinc-500">先に置き場を入れて保存してください</span>}
        </div>
      </Card>

      <Card id="backup-list" title="世代の一覧" hint={expert ? "「戻す」は、今の状態を 1 世代残してから予約します。再起動すると適用されます。" : "戻す操作は、エキスパートモードを入にすると出ます。"}>
        {restartHint && <p role="status" data-testid="backup-restart" className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs font-medium text-amber-900 dark:text-amber-300">{restartHint}</p>}
        {view.generations.length === 0 ? <p className="text-xs text-zinc-500">まだ世代がありません</p> : (
          <ul className="divide-y divide-zinc-200 text-xs dark:divide-zinc-800" data-testid="backup-generations">
            {view.generations.map((g) => (
              <li key={g.name} className="flex min-h-11 items-center justify-between gap-3 py-1.5">
                <span className="num min-w-0">{when(g.at)}<span className="text-zinc-500">　{size(g.size)}{g.kind === "pre" ? "・戻す前の控え" : ""}</span></span>
                {expert && <button type="button" className={`${ghost} shrink-0 text-red-600`} disabled={busy} aria-label={`${when(g.at)} の世代に戻す`}
                  onClick={() => { if (window.confirm(`${when(g.at)} の状態に戻しますか？\nその後の変更は失われます（今の状態は 1 世代残します）。再起動すると適用されます。`)) act(restore, g.name, (r) => setRestartHint(r.restart_hint)); }}>戻す</button>}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}
