import { useState } from "react";
import { useBench, useBenchAddress, useBenchCancel, useBenchDownload, useBenchModelDownload, useBenchRun, useBenchStart, type BenchRow, type BenchRun } from "../../api/qnap";
import { useToasts } from "../../stores";
import { Card, field, ghost, primary } from "./settingsUi";

const fmt = (n: number | null | undefined, d = 1) => (n == null ? "—" : n.toLocaleString("ja-JP", { maximumFractionDigits: d }));
const when = (sec: number) => (sec ? new Date(sec * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
const gb = (n: number | null | undefined) => (n ? `${(n / (1 << 30)).toFixed(1)} GB` : "—");
const STATUS: Record<string, string> = { queued: "待機中", waiting: "ほかの要求の終わりを待っています", loading: "モデルを読み込み中", running: "測定中", restoring: "もとのモデルに戻しています", done: "完了", failed: "失敗", cancelled: "取り消し" };
const KIND: Record<string, string> = { short: "短い仕事", summary: "記事の要約", translate: "英→日の翻訳", keywords: "話題の語" };
const SETS = ["short", "summary", "translate", "keywords"] as const;
const DEVICE: Record<string, string> = { cpu: "CPU", gpu: "内蔵 GPU" };

/** 設定 → QNAP のベンチマーク。ふだんは「測る」ボタンと前回の結果だけ（今のモデル・設定で、短い仕事＋記事の要約）。モデルと設定の選択・過去の結果の比較・モデルの取得はエキスパートで開く。
 *  QNAP 側は token 不要（LAN だけ）なので、ペアリングしていなくても住所だけで測れる。記事は Noesis の公開のニュースから選んで渡す（守る資料は渡さない）。流している間、QNAP のほかの LLM の要求は待たされる。 */
export function QnapBenchCard() {
  const toast = useToasts((s) => s.show);
  const q = useBench();
  const o = q.data;
  const start = useBenchStart(), cancel = useBenchCancel(), setAddr = useBenchAddress(), dl = useBenchModelDownload();
  const dls = useBenchDownload(!!o);
  const [url, setUrl] = useState("");
  const [model, setModel] = useState(""), [threads, setThreads] = useState(""), [context, setContext] = useState(""), [ubatch, setUbatch] = useState(""), [cacheReuse, setCacheReuse] = useState("");
  const [device, setDevice] = useState(""), [gpuLayers, setGpuLayers] = useState(""), [cacheOff, setCacheOff] = useState(false), [thinking, setThinking] = useState(false), [draft, setDraft] = useState(""), [nMax, setNMax] = useState("");
  const [sets, setSets] = useState<string[]>(["short", "summary"]), [articles, setArticles] = useState(3), [label, setLabel] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [hf, setHf] = useState({ url: "", filename: "", sha256: "" });
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const running = o?.running ?? null;
  const last: BenchRun | undefined = running ?? o?.runs[0];
  const detail = useBenchRun(open);
  const num = (v: string) => (v.trim() === "" ? undefined : Number(v));
  const go = () => {
    const settings: Record<string, unknown> = { thinking };
    for (const [k, v] of [["threads", num(threads)], ["context", num(context)], ["ubatch", num(ubatch)], ["cache_reuse", num(cacheReuse)], ["spec_draft_n_max", num(nMax)]] as const) if (v !== undefined) settings[k] = v;
    if (cacheOff) settings.prompt_cache = false;
    if (device) settings.device = device;
    if (gpuLayers) settings.gpu_layers = gpuLayers;
    if (draft) settings.spec_draft_model = draft === "-" ? "" : draft;
    start.mutate({ model, settings, sets, articles, label }, { onSuccess: () => toast("QNAP で測り始めました（流している間、QNAP のほかの AI の要求は待たされます）", "success"), onError: fail });
  };
  const mtp = (o?.models ?? []).filter((m) => /mtp/i.test(m.name));
  return (
    <Card id="qnap-bench" title="QNAP のベンチマーク" hint="QNAP の QnapAssistant（v0.7.0 以降）で llama.cpp の速さを測ります。LAN の中だけ・鍵は要りません。測っている間、QNAP のほかの AI の要求は待たされ、終わるともとのモデルと設定に戻ります。記事は Noesis の公開のニュースを渡します。">
      {!o && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && (
        <form className="space-y-2" data-testid="bench-address-form" onSubmit={(e) => { e.preventDefault(); setAddr.mutate(url.trim(), { onSuccess: () => toast("住所を保存しました", "success"), onError: fail }); }}>
          <p className="text-xs text-amber-700 dark:text-amber-300" role="alert" data-testid="bench-error">{q.error instanceof Error ? q.error.message : "読めませんでした"}</p>
          <label className="block text-xs font-medium">QNAP の QnapAssistant の住所<input className={`${field} mt-1 w-full`} inputMode="url" placeholder="http://QNAP のホスト:11435" value={url} onChange={(e) => setUrl(e.target.value)} data-testid="bench-url" /></label>
          <button type="submit" className={primary} disabled={setAddr.isPending || url.trim().length < 8}>住所を決める</button>
        </form>
      )}
      {o && (
        <>
          <div className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-700" role="status" data-testid="bench-status">
            {running ? (
              <>
                <p className="font-semibold" data-testid="bench-running">{STATUS[running.status] ?? running.status}（{running.done}/{running.total}）<span className="font-normal text-zinc-500"> · {running.model}</span></p>
                <div className="mt-2 h-1.5 overflow-hidden rounded bg-zinc-200 dark:bg-zinc-700"><div className="h-full bg-accent-600" style={{ width: `${running.total ? (100 * running.done) / running.total : 0}%` }} /></div>
              </>
            ) : last ? (
              <>
                <p className="font-semibold" data-testid="bench-last">前回: {last.model} · {DEVICE[last.device ?? ""] ?? last.device ?? "—"} · {STATUS[last.status] ?? last.status}</p>
                <p className="num mt-1 text-zinc-500">生成 {fmt(last.summary?.gen_tps)} tok/s · 読み込み（プロンプト）{fmt(last.summary?.prompt_tps)} tok/s · {fmt(last.summary?.seconds)} 秒 · 最高 {fmt(last.summary?.temp_max_c, 0)}℃ · {when(last.started_at)}</p>
                {last.error && <p className="mt-1 text-amber-700 dark:text-amber-300">{last.error}</p>}
                {!last.restored && last.status !== "queued" && <p className="mt-1 font-medium text-amber-700 dark:text-amber-300">もとのモデルへ戻せませんでした{last.restore_error ? `: ${last.restore_error}` : ""}（QNAP の画面で確認してください）</p>}
              </>
            ) : <p className="text-zinc-500">まだ測っていません。</p>}
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={primary} disabled={!!running || start.isPending} onClick={go} data-testid="bench-go">{start.isPending ? "送っています…" : "いまのモデルで測る"}</button>
            {running && <button type="button" className={ghost} disabled={cancel.isPending} onClick={() => cancel.mutate(running.id, { onSuccess: () => toast("取り消しました。もとに戻しています", "success"), onError: fail })}>取り消す</button>}
          </div>
          <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid="bench-expert">
            <summary className="min-h-11 cursor-pointer content-center text-xs font-medium text-accent-700 dark:text-accent-300">詳細（エキスパート）</summary>
            <div className="space-y-3 pt-2 text-xs">
              <p className="num text-zinc-500">QNAP: {o.address}{o.paired ? "（ペアリング済み）" : "（鍵なし）"}</p>
              <div className="grid gap-2 sm:grid-cols-2">
                <label className="block font-medium">モデル<select className={`${field} mt-1 w-full`} value={model} onChange={(e) => setModel(e.target.value)} data-testid="bench-model"><option value="">今のモデル</option>{o.models.map((m) => <option key={m.path} value={m.path}>{m.name}（{gb(m.size)}）{m.selected ? " · 使用中" : ""}</option>)}</select></label>
                <label className="block font-medium">端末<select className={`${field} mt-1 w-full`} value={device} onChange={(e) => setDevice(e.target.value)}><option value="">設定のまま</option><option value="auto">自動</option><option value="cpu">CPU</option><option value="gpu">内蔵 GPU</option></select></label>
                <label className="block font-medium">スレッド<input className={`${field} mt-1 w-full`} inputMode="numeric" placeholder="設定のまま" value={threads} onChange={(e) => setThreads(e.target.value)} data-testid="bench-threads" /></label>
                <label className="block font-medium">文脈の長さ<input className={`${field} mt-1 w-full`} inputMode="numeric" placeholder="設定のまま" value={context} onChange={(e) => setContext(e.target.value)} /></label>
                <label className="block font-medium">ubatch<input className={`${field} mt-1 w-full`} inputMode="numeric" placeholder="設定のまま" value={ubatch} onChange={(e) => setUbatch(e.target.value)} /></label>
                <label className="block font-medium">GPU 層（all か数）<input className={`${field} mt-1 w-full`} placeholder="設定のまま" value={gpuLayers} onChange={(e) => setGpuLayers(e.target.value)} /></label>
                <label className="block font-medium">cache-reuse（0 で無し）<input className={`${field} mt-1 w-full`} inputMode="numeric" placeholder="設定のまま" value={cacheReuse} onChange={(e) => setCacheReuse(e.target.value)} /></label>
                <label className="block font-medium">MTP の先読み（Gemma 4）<select className={`${field} mt-1 w-full`} value={draft} onChange={(e) => setDraft(e.target.value)} data-testid="bench-mtp"><option value="">設定のまま</option><option value="-">使わない</option>{mtp.map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}</select></label>
                {draft && draft !== "-" && <label className="block font-medium">先読みの最大数（1〜16）<input className={`${field} mt-1 w-full`} inputMode="numeric" value={nMax} onChange={(e) => setNMax(e.target.value)} /></label>}
              </div>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={cacheOff} onChange={(e) => setCacheOff(e.target.checked)} />prompt cache を切る</label>
                <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={thinking} onChange={(e) => setThinking(e.target.checked)} />思考を切らない（既定は切る）</label>
              </div>
              <fieldset className="flex flex-wrap items-center gap-x-4"><legend className="font-medium">仕事の組</legend>
                {SETS.map((s) => <label key={s} className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={sets.includes(s)} onChange={(e) => setSets(e.target.checked ? [...sets, s] : sets.filter((x) => x !== s))} data-testid={`bench-set-${s}`} />{KIND[s]}</label>)}
                <label className="flex min-h-11 items-center gap-2">記事の数<input className={`${field} w-16`} type="number" min={0} max={8} value={articles} onChange={(e) => setArticles(Math.max(0, Math.min(8, Number(e.target.value) || 0)))} data-testid="bench-articles" /></label>
              </fieldset>
              <label className="block font-medium">名前（比べるときの目印）<input className={`${field} mt-1 w-full`} maxLength={80} value={label} onChange={(e) => setLabel(e.target.value)} /></label>
              <button type="button" className={primary} disabled={!!running || start.isPending || sets.length === 0} onClick={go} data-testid="bench-go-custom">この設定で測る</button>
              {o.table.length > 0 && (
                <div className="overflow-x-auto" data-testid="bench-table-wrap">
                  <table className="num w-full min-w-[34rem] text-left" data-testid="bench-table">
                    <caption className="pb-1 text-left font-medium">過去の結果（新しい順・QNAP の記録）</caption>
                    <thead className="text-zinc-500"><tr><th>日時</th><th>名前・モデル</th><th>端末</th><th>生成 tok/s</th><th>読み込み tok/s</th><th>秒</th><th>℃</th></tr></thead>
                    <tbody>{o.table.map((r: BenchRow) => (
                      <tr key={r.id} className="border-t border-zinc-200 dark:border-zinc-700">
                        <td>{when(r.started_at)}</td>
                        <td><button type="button" className="min-h-11 text-left underline" onClick={() => setOpen(open === r.id ? null : r.id)}>{r.label || r.model}</button><span className="block text-zinc-500">{r.label ? r.model : ""} {r.settings.THREADS ? `T${r.settings.THREADS}` : ""} {r.settings.SPEC_DRAFT_MODEL ? "MTP" : ""}</span></td>
                        <td>{DEVICE[r.device] ?? r.device}</td><td>{fmt(r.gen_tps)}</td><td>{fmt(r.prompt_tps)}</td><td>{fmt(r.seconds)}</td><td>{fmt(r.temp_max_c, 0)}</td>
                      </tr>))}</tbody>
                  </table>
                </div>
              )}
              {open && detail.data && (
                <div className="rounded-lg border border-zinc-200 p-2 dark:border-zinc-700" data-testid="bench-detail">
                  <p className="font-medium">読み込み {fmt(detail.data.load_seconds)} 秒 · {detail.data.device_note}</p>
                  <ul className="num mt-1 space-y-1">{detail.data.results.map((r) => <li key={r.id}>{KIND[r.kind] ?? r.kind}{r.title ? `「${r.title.slice(0, 30)}」` : ""}: {r.ok ? `${fmt(r.seconds)} 秒 · 生成 ${fmt(r.gen_tps)}（${r.gen_tokens} トークン）· 読み込み ${fmt(r.prompt_tps)}（${r.prompt_tokens}）· メモリ最大 ${gb(r.server_rss_peak_bytes)}` : `失敗 ${r.error ?? ""}`}{r.ok && <span className="block break-words text-zinc-500">{r.answer.slice(0, 160)}</span>}</li>)}</ul>
                </div>
              )}
              <form className="space-y-2 border-t border-zinc-200 pt-3 dark:border-zinc-700" data-testid="bench-download-form" onSubmit={(e) => { e.preventDefault(); dl.mutate(hf, { onSuccess: () => toast("QNAP で取得を始めました", "success"), onError: fail }); }}>
                <p className="font-medium">モデルを QNAP に取得する（Hugging Face の URL と SHA-256 が要ります）</p>
                <input className={`${field} w-full`} placeholder="https://huggingface.co/…/resolve/main/….gguf" value={hf.url} onChange={(e) => setHf({ ...hf, url: e.target.value })} aria-label="Hugging Face の URL" data-testid="bench-hf-url" />
                <input className={`${field} w-full`} placeholder="保存するファイル名（.gguf）" value={hf.filename} onChange={(e) => setHf({ ...hf, filename: e.target.value })} aria-label="ファイル名" data-testid="bench-hf-name" />
                <input className={`${field} w-full font-mono`} placeholder="SHA-256（64 桁）" maxLength={64} value={hf.sha256} onChange={(e) => setHf({ ...hf, sha256: e.target.value.trim() })} aria-label="SHA-256" data-testid="bench-hf-sha" />
                <button type="submit" className={ghost} disabled={dl.isPending || !!dls.data?.active || !/^https:\/\/(huggingface\.co|hf\.co)\//i.test(hf.url) || !/^[0-9a-fA-F]{64}$/.test(hf.sha256) || !/\.gguf$/i.test(hf.filename)}>取得する</button>
                {dls.data && dls.data.status && dls.data.status !== "idle" && <p className="num text-zinc-500" data-testid="bench-dl-state">{dls.data.name}: {dls.data.status}{dls.data.total_bytes ? `（${gb(dls.data.written_bytes)} / ${gb(dls.data.total_bytes)}）` : ""}{dls.data.error ? ` — ${dls.data.error}` : ""}</p>}
              </form>
            </div>
          </details>
        </>
      )}
    </Card>
  );
}
