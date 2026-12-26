import { Link } from "react-router-dom";
import { useRef, useState } from "react";
import { Toggle } from "../models/formControls";
import { useCancelPending, useMakeExport, useMigration, useStage, useUploadArchive, type MigrationInspect, type MigrationUpload } from "../../api/migration";
import { useToasts } from "../../stores";
import { Card, ghost, primary } from "./settingsUi";

const when = (iso?: string) => (iso ? new Date(iso).toLocaleString("ja-JP", { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
const mb = (n: number) => `${(n / 1048576).toFixed(n < 10485760 ? 1 : 0)} MB`;

function Contents({ info }: { info: MigrationInspect }) {
  return (
    <div data-testid="migration-contents" className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-700">
      <p className="num">{when(info.created_at)} に書き出し・アプリ {info.app_version}・{info.files} ファイル・{mb(info.bytes)}</p>
      <ul className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3">
        {info.highlights.map((h) => <li key={h.key} className="flex justify-between gap-2"><span className="text-zinc-500">{h.label}</span><span className="num font-medium">{h.count.toLocaleString("ja-JP")}</span></li>)}
      </ul>
      <p className="mt-2">{info.has_settings ? "設定を含みます。" : "設定は含みません。"}{info.includes_secrets ? "暗号化の鍵・秘密・API トークンを含みます。" : "暗号化の鍵・秘密・API トークンは含みません（この機械のものを残します）。"}</p>
    </div>
  );
}

/** 設定 → データの移行。デスクトップの全データを QNAP へ（または逆）移す: 書き出し → 取り込みの検査 → 予約 → アプリの再起動で適用。 */
export function MigrationCard() {
  const toast = useToasts((s) => s.show);
  const q = useMigration();
  const make = useMakeExport(), upload = useUploadArchive(), stage = useStage(), cancel = useCancelPending();
  const [secrets, setSecrets] = useState(true);
  const [checked, setChecked] = useState<MigrationUpload | null>(null);
  const [agree, setAgree] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const s = q.data;
  const err = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const exportNow = () => make.mutate(secrets, {
    onSuccess: (r) => { const a = document.createElement("a"); a.href = `/api/v1/migration/export/${r.id}`; a.download = r.name; document.body.append(a); a.click(); a.remove(); toast(`書き出しました（${mb(r.size)}）`, "success"); },
    onError: err,
  });
  const pick = (f: File | undefined) => {
    if (!f) return;
    setChecked(null); setAgree(false);
    upload.mutate(f, { onSuccess: setChecked, onError: err });
  };
  const confirm = () => checked && stage.mutate(checked.id, { onSuccess: () => { setChecked(null); setAgree(false); toast("取り込みを予約しました", "success"); }, onError: err });
  return (
    <Card id="data-migration" title="データの移行" hint="記事・Things・イベント・地図・分析・知識・翻訳・画像・取得先・設定・利用者を、1 つのファイルにして別の機械へ移します（デスクトップ → QNAP）。待ち受けの設定（host・port）は移しません。">
      <section className="space-y-2" aria-label="書き出し">
        <h3 className="text-xs font-semibold">書き出し</h3>
        <Toggle label="暗号化の鍵・秘密・API トークンを含める" hint="含めると OpenRouter の鍵や AONEXIS とのつなぎも移ります。ファイルの扱いに注意してください。切にすると、移した先で鍵とつなぎをもう一度設定します" value={secrets} onChange={setSecrets} disabled={make.isPending} />
        <button type="button" data-testid="migration-export" className={primary} disabled={make.isPending} onClick={exportNow}>{make.isPending ? "作っています…（データが大きいと数分かかります）" : "書き出す"}</button>
        <p className="text-xs text-zinc-500">ログインの状態は移しません。翻訳モデル（models/）は大きいので移しません。移した先の設定の「翻訳」で取得し直してください。</p>
      </section>

      <section className="space-y-2 border-t border-zinc-100 pt-3 dark:border-zinc-800" aria-label="取り込み">
        <h3 className="text-xs font-semibold">取り込み</h3>
        {s?.pending ? (
          <div role="status" data-testid="migration-pending" className="space-y-2 rounded-xl border border-amber-500/50 bg-amber-500/10 p-3 text-xs">
            <p className="font-semibold">取り込みを予約しています（{when(s.pending.staged_at)}）。まだ置き換わっていません。</p>
            <Contents info={s.pending.result} />
            <p>{s.restart_hint}。いまのデータは data の restore-backup-&lt;時刻&gt;/ へ退避して置き換わります。</p>
            <button type="button" className={ghost} disabled={cancel.isPending} onClick={() => cancel.mutate(undefined, { onSuccess: () => toast("予約を取り消しました", "success"), onError: err })}>予約を取り消す</button>
          </div>
        ) : (
          <>
            <input ref={file} type="file" accept=".gz,.tgz,application/gzip" aria-label="書き出したファイル" className="hidden" onChange={(e) => { pick(e.target.files?.[0]); e.target.value = ""; }} />
            <button type="button" data-testid="migration-pick" className={ghost} disabled={upload.isPending} onClick={() => file.current?.click()}>{upload.isPending ? "送って検査しています…" : "ファイルを選ぶ"}</button>
            {s && <p className="text-xs text-zinc-500">大きさの上限 {mb(s.max_upload_bytes)}。<Link to="/settings/archive" className="text-accent-700 underline dark:text-accent-300">「保存」で変える ›</Link>（エキスパート）</p>}
          </>
        )}
        {checked && (
          <div data-testid="migration-confirm" className="space-y-2">
            <p className="text-xs font-semibold">検査に通りました。中身は次のとおりです。</p>
            <Contents info={checked.inspect} />
            <p role="alert" className="rounded-lg border border-red-500/40 px-3 py-2 text-xs"><b>いまのデータは退避して、このファイルの中身に置き換わります。</b>置き換えはアプリの再起動のときに行います。</p>
            <label className="flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" data-check checked={agree} onChange={(e) => setAgree(e.target.checked)} className="h-4 w-4" />上の内容を確かめました</label>
            <div className="flex gap-2">
              <button type="button" data-testid="migration-stage" className={primary} disabled={!agree || stage.isPending} onClick={confirm}>取り込みを予約する</button>
              <button type="button" className={ghost} onClick={() => { setChecked(null); setAgree(false); }}>やめる</button>
            </div>
          </div>
        )}
      </section>

      {s?.last && (
        <p data-testid="migration-last" className={`rounded-xl border px-3 py-2 text-xs ${s.last.ok ? "border-emerald-500/50 bg-emerald-500/10" : "border-red-500/50 bg-red-500/10"}`}>
          {s.last.ok ? `✓ ${when(s.last.at)} に取り込みました。前のデータは ${s.last.backup} に退避しています（不要になったら削除できます）。` : `✗ ${when(s.last.at)} の取り込みに失敗しました（元へ戻しています）: ${s.last.error}`}
        </p>
      )}
    </Card>
  );
}
