import { useState } from "react";
import { useConnectorMutations, useConnectors, usePurgeMutations, usePurgeStatus, useSitemapProbe, useSitemapSuggestions, type Connector, type PurgePlan, type SettingValue, type SitemapProbe } from "../../api/connectors";
import { useToasts } from "../../stores";

const btn = "min-h-11 shrink-0 rounded-lg border border-zinc-300 px-3 text-xs hover:border-zinc-400 disabled:opacity-40 dark:border-zinc-700";
const input = "h-11 min-w-0 rounded-lg border border-zinc-300 bg-white px-2 text-xs dark:border-zinc-700 dark:bg-zinc-900";
const STATUS: Record<string, { label: string; cls: string }> = {
  confirmed: { label: "確認済み", cls: "border-emerald-500/60 text-emerald-800 dark:text-emerald-300" },
  partial: { label: "一部確認", cls: "border-amber-500/60 text-amber-800 dark:text-amber-300" },
  per_site: { label: "サイトごと", cls: "border-sky-500/60 text-sky-800 dark:text-sky-300" },
  unconfirmed: { label: "未確認", cls: "border-red-500/60 text-red-800 dark:text-red-300" },
};
const REDIST: Record<string, string> = { allowed: "可", conditional: "条件つき", forbidden: "不可", unknown: "未確認" };
const SETTING_LABEL: Record<string, string> = {
  topics: "トピック", window_days: "直近の日数", min_stars: "最低のスター数", per_topic: "トピックごとの件数", watch_stars: "監視のリポジトリのスター数も取る",
  authors: "作者", tags: "タグ", pipelines: "pipeline", watch_models: "監視のモデル", limit: "件数", relations: "派生の種類", filter: "フィルタ", search: "検索語", days: "直近の日数",
  per_page: "1 回の件数", batch: "1 回に解決する DOI", depth: "引用をたどる段（1〜2）", seeds: "1 回にたどる論文", per_paper: "1 論文あたりの件数", second_level: "2 段目にたどる数",
  per_query: "1 回の問いの件数", series: "系列（DB:系列コード）", last_points: "取り込む点の数", tables: "統計表 ID", terms: "検索語", house: "院（空なら全部）", per_term: "1 語の件数",
  laws: "法令（法令 ID か法令番号）", max_revisions: "取り込む版の数", sec_codes: "証券コード（空なら上場会社すべて）", chains: "チェーン", protocols: "プロトコル（slug）", stablecoins_top: "ステーブルコインの上位",
  rwa_top: "RWA の上位", coins: "銘柄の id", vs: "通貨", queries: "検索語", from_interests: "チャンネルの語・ウォッチ（公開の物）からも問いを作る", max_queries: "関心から作る問いの数（1〜10）", timespan: "期間（例 1d）", max_records: "1 問いの件数", packages: "パッケージ", per_package: "1 パッケージの件数", sites: "サイト（名前 | サイトのトップか sitemap の URL を 1 行ずつ。トップなら sitemap を自動で探します）", max_urls: "1 サイトの URL の数", pages: "ページ（名前 | URL を 1 行ずつ）",
};
/** connector ごとの名前（同じ名前の設定が connector で意味の違うもの・その connector だけの設定）。無ければ SETTING_LABEL を使う。 */
const NDL_LABEL: Record<string, string> = {
  month: "書誌の月（YYYYMM）", ndc_prefixes: "対象の NDC（記号の先頭）", fields: "対象の分野", rights: "権利の区分", access: "公開の範囲", rows_per_run: "1 回に読む行の数", max_file: "ファイル番号の上限",
  books_per_run: "1 回の冊数", depth: "どこまで読み込むか（P1 本文・P3 知識・P4 深く）", daily_books: "1 日の冊数", delay_sec: "1 件ごとの待ち（秒）", image_cache_gb: "原本・画像の置き場の上限（GB）",
  contact_registered: "継続利用の連絡を済ませた（切のままだと全文は 1,000 冊で止まります）", weights: "優先度の重み", field_weights: "分野ごとの重み", backoff_seconds: "429・5xx の最初の待ち（秒）", zip_max_mb: "ZIP の大きさの上限（MB）",
};
const CONNECTOR_LABEL: Record<string, Record<string, string>> = { ndl_catalog: NDL_LABEL, ndl_text: NDL_LABEL };
const settingLabel = (cid: string, k: string) => CONNECTOR_LABEL[cid]?.[k] ?? SETTING_LABEL[k] ?? k;
const when = (iso: string) => (iso ? new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
const pct = (a: number, b: number) => (b > 0 ? Math.min(100, Math.round((a * 100) / b)) : 100);

function Bar({ label, used, max, unit, testId }: { label: string; used: number; max: number; unit: string; testId: string }) {
  const p = pct(used, max);
  return (
    <div data-testid={testId}>
      <div className="flex justify-between gap-2 text-[11px]"><span className="text-zinc-500">{label}</span><span className="num">{used.toLocaleString()} / {max.toLocaleString()} {unit}</span></div>
      <div role="progressbar" aria-label={label} aria-valuenow={p} aria-valuemin={0} aria-valuemax={100} className="mt-0.5 h-1.5 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-700">
        <div className={`h-full ${p >= 100 ? "bg-red-500" : p >= 80 ? "bg-amber-500" : "bg-accent-600"}`} style={{ width: `${p}%` }} /></div>
    </div>
  );
}

const isSites = (v: SettingValue): v is { name: string; url: string }[] => Array.isArray(v) && v.length > 0 && typeof v[0] === "object";
const toText = (v: SettingValue): string => (isSites(v) ? v.map((r) => `${r.name} | ${r.url}`).join("\n") : Array.isArray(v) ? (v as string[]).join(", ") : String(v));
function fromText(old: SettingValue, key: string, text: string): SettingValue {
  if (typeof old === "boolean") return text === "true";
  if (typeof old === "number") return Number(text);
  if (Array.isArray(old)) {
    if (isSites(old) || key === "sites" || key === "pages") {
      return text.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
        const [name, url] = l.includes("|") ? l.split("|").map((x) => x.trim()) : ["", l];
        return { name, url };
      });
    }
    return text.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
  }
  return text;
}

/** sitemap の候補: 登録済みの取得先のドメイン（RSS の有る・無いを問わない）。「調べる」で sitemap を探し（robots.txt を守る）、見つかれば「追加」。入れるのは利用者。 */
function SitemapSuggestions({ sites, onAdd }: { sites: { name: string; url: string }[]; onAdd: (row: { name: string; url: string }) => void }) {
  const q = useSitemapSuggestions(true);
  const probe = useSitemapProbe();
  const toast = useToasts((s) => s.show);
  const [found, setFound] = useState<Record<string, SitemapProbe>>({});
  const have = new Set(sites.map((s) => { try { return new URL(s.url).hostname; } catch { return ""; } }));
  const rows = (q.data?.suggestions ?? []).filter((r) => !have.has(r.domain)).slice(0, 12);
  if (rows.length === 0) return <p className="text-[11px] text-zinc-500" data-testid="sitemap-suggest-empty">登録済みの取得先に、まだ入れていないサイトの候補はありません。</p>;
  return (
    <div className="space-y-1.5" data-testid="sitemap-suggest">
      <p className="text-[11px] font-semibold">候補（登録済みの取得先のサイト・RSS の有る無しは問いません）</p>
      <ul className="space-y-1.5">
        {rows.map((r) => {
          const f = found[r.domain];
          return (
            <li key={r.domain} className="rounded-lg border border-zinc-200 px-2 py-1.5 text-[11px] dark:border-zinc-700" data-testid="sitemap-suggest-row" data-domain={r.domain}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="w-full break-all font-medium">{r.domain}</span>
                <span className="text-zinc-500">{r.has_feed ? "RSS あり" : "RSS なし"}・取得先 {r.sources} 件</span>
                <button type="button" className={btn} disabled={probe.isPending} data-testid="sitemap-probe"
                  onClick={() => probe.mutate(r.url, { onSuccess: (res) => setFound({ ...found, [r.domain]: res }), onError: (e) => toast(e instanceof Error ? e.message : "調べられませんでした", "error") })}>{probe.isPending ? "調べています…" : "sitemap を調べる"}</button>
              </div>
              {f && (f.roots.length === 0
                ? <p className="mt-1 text-zinc-500" data-testid="sitemap-probe-none">sitemap が見つかりませんでした。{f.notes.join("・")}</p>
                : <div className="mt-1 space-y-1" data-testid="sitemap-probe-found">
                  {f.roots.map((x) => <p key={x.url} className="break-all text-zinc-600 dark:text-zinc-300">{x.url}（{x.kind === "index" ? "index" : `${x.urls} URL`}{x.newest ? `・最新 ${x.newest}` : ""}{x.news ? "・News sitemap" : ""}）</p>)}
                  <button type="button" className={btn} data-testid="sitemap-add" onClick={() => onAdd({ name: r.domain, url: r.url })}>このサイトを追加</button>
                </div>)}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

const PURGE_LABEL: Record<string, string> = { jobs: "仕事", books: "分野 books の文書", documents: "体系の文書・項目・根拠", mentions: "概念との結び", classes: "分類", demand: "需要・pin", store: "原本の置き場", connectors: "connector の状態" };
const PURGE_NAME = "国会図書館";

/** 国会図書館の 2 枚のカードの詳細だけに置く「この取得先のデータを消す」。見積り（何も消さない）→ 名前の入力で確認 → 小分けに裏で実行。進み具合は 2 秒ごとに読む。 */
function PurgeSection() {
  const toast = useToasts((s) => s.show);
  const info = usePurgeStatus(true);
  const m = usePurgeMutations();
  const [plan, setPlan] = useState<PurgePlan | null>(null);
  const [typed, setTyped] = useState("");
  const st = info.data?.status;
  const err = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const replica = info.data?.role === "replica";
  return (
    <div className="space-y-2 rounded-lg border border-red-500/30 p-2 text-[11px]" data-testid="purge-section">
      <p className="font-semibold">この取得先のデータを消す</p>
      <p className="text-zinc-500">国会図書館の本・原本・結び・概念（国会図書館だけに結ばれたもの）・仕事を、小分けにまとめて消し、2 つの connector を切にします。元に戻せません（取り直しは新しく取得し直し）。</p>
      {replica && <p role="note" className="text-amber-800 dark:text-amber-300">この Noesis は写しです。正本で実行してください（写しへは同期で届きます）。</p>}
      {st && st.state !== "idle" && (
        <div data-testid="purge-status" data-state={st.state}>
          <p>状態: {{ running: "実行中", done: "完了", failed: "失敗（もう一度押すと続きから消します）", interrupted: "途中で止まりました（もう一度押すと続きから消します）" }[st.state] ?? st.state}{st.finished_at ? `（${when(st.finished_at)}）` : ""}</p>
          {st.error && <p role="alert">{st.error}</p>}
          <ul className="mt-1 grid gap-1 sm:grid-cols-2">{Object.entries(st.phases ?? {}).map(([k, v]) => <li key={k}><Bar label={PURGE_LABEL[k] ?? k} used={v.done} max={v.total} unit="件" testId={`purge-bar-${k}`} /></li>)}</ul>
        </div>
      )}
      {!replica && st?.state !== "running" && !plan && (
        <button type="button" className={btn} disabled={m.estimate.isPending} data-testid="purge-estimate" onClick={() => m.estimate.mutate(undefined, { onSuccess: (r) => setPlan(r), onError: err })}>{m.estimate.isPending ? "数えています…" : "消すものを数える（まだ消しません）"}</button>
      )}
      {plan && st?.state !== "running" && (
        <div className="space-y-2" data-testid="purge-plan">
          <ul className="grid gap-x-4 gap-y-0.5 sm:grid-cols-2">
            <li>分野 books の国会図書館の本: <b className="num">{plan.books.docs.toLocaleString()}</b> 冊（全文あり {(plan.books.docs - (plan.books.stages.P0 ?? 0)).toLocaleString()}）</li>
            <li>原本の置き場: <b className="num">{plan.store.pids.toLocaleString()}</b> 冊・{(plan.store.bytes / 1024 / 1024).toFixed(1)} MB</li>
            <li>項目 {plan.claims.toLocaleString()}・根拠 {plan.evidences.toLocaleString()}・関係 {plan.relationships.toLocaleString()}</li>
            <li>概念との結び {plan.mentions.toLocaleString()}・分類 {plan.classes.toLocaleString()}・需要 {plan.demand.toLocaleString()}・仕事 {plan.jobs.toLocaleString()}</li>
            <li>概念: 消す <b className="num">{plan.entities.delete.toLocaleString()}</b>・残す {plan.entities.keep.toLocaleString()}（辞書・ほかの資料と結ぶもの）</li>
            <li>残す: 分野 books の国会図書館以外の文書 {plan.books_other.toLocaleString()} 冊</li>
          </ul>
          <label className="flex flex-wrap items-end gap-2">
            <span className="flex flex-col gap-0.5">続けるには「{PURGE_NAME}」と入力<input className={`${input} w-44`} value={typed} onChange={(e) => setTyped(e.target.value)} data-testid="purge-name" /></span>
            <button type="button" className={`${btn} border-red-500/60 text-red-800 dark:text-red-300`} disabled={typed !== PURGE_NAME || m.purge.isPending} data-testid="purge-run"
              onClick={() => m.purge.mutate(undefined, { onSuccess: () => { setPlan(null); setTyped(""); toast("消し始めました。進み具合はここに出ます", "success"); }, onError: err })}>{m.purge.isPending ? "始めています…" : "消す"}</button>
            <button type="button" className={btn} onClick={() => { setPlan(null); setTyped(""); }}>やめる</button>
          </label>
        </div>
      )}
      {!replica && st && ["done", "failed", "interrupted"].includes(st.state) && !plan && (
        <button type="button" className={btn} disabled={m.estimate.isPending} onClick={() => m.estimate.mutate(undefined, { onSuccess: (r) => setPlan(r), onError: err })}>もう一度数える</button>
      )}
    </div>
  );
}

function ConnectorCard({ c }: { c: Connector }) {
  const toast = useToasts((s) => s.show);
  const m = useConnectorMutations();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState(String(c.daily_items));
  const [mb, setMb] = useState(String(c.daily_mb));
  const [every, setEvery] = useState(String(c.interval_minutes));
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [key, setKey] = useState("");
  const [ack, setAck] = useState(c.terms_ack);
  const err = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const st = STATUS[c.terms.status] ?? STATUS.unconfirmed;
  const busy = m.patch.isPending;
  const keyMissing = c.key_required && !c.has_key;
  const saveBudget = () => m.patch.mutate({ id: c.id, body: { daily_items: Number(items), daily_mb: Number(mb), interval_minutes: Number(every) } }, { onSuccess: () => toast("保存しました", "success"), onError: err });
  const saveSettings = () => {
    const settings: Record<string, SettingValue> = {};
    for (const [k, v] of Object.entries(c.settings)) if (k in draft) settings[k] = fromText(v, k, draft[k]);
    m.patch.mutate({ id: c.id, body: { settings } }, { onSuccess: () => { setDraft({}); toast("設定を保存しました", "success"); }, onError: err });
  };
  const toggle = (on: boolean) => m.patch.mutate({ id: c.id, body: { enabled: on, ...(on && c.needs_ack ? { terms_ack: ack } : {}) } }, { onError: err });
  return (
    <li className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700" data-testid="connector-row" data-id={c.id} data-enabled={c.enabled}>
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-[10rem] flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <button type="button" className="text-left text-sm font-medium break-words" aria-expanded={open} onClick={() => setOpen(!open)} data-testid="connector-open">{c.label}</button>
            <span className="rounded bg-zinc-100 px-1.5 text-[10px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{c.kind_label}</span>
            {c.adapted && <span className="rounded border border-zinc-300 px-1.5 text-[10px] text-zinc-600 dark:border-zinc-600 dark:text-zinc-300">既存の取得</span>}
            <span className={`rounded border px-1.5 text-[10px] ${st.cls}`} data-testid="connector-terms-status">利用条件: {st.label}</span>
            {c.key_required && <span className={`rounded border px-1.5 text-[10px] ${keyMissing ? "border-amber-500/60 text-amber-800 dark:text-amber-300" : "border-emerald-500/60 text-emerald-800 dark:text-emerald-300"}`} data-testid="connector-key-badge">{keyMissing ? "鍵が要る" : "鍵あり"}</span>}
          </div>
          <p className="mt-0.5 text-[11px] leading-relaxed text-zinc-500">{c.desc}</p>
        </div>
        <label className="flex min-h-11 items-center gap-1 text-[11px]">
          <input type="checkbox" role="switch" checked={c.enabled} disabled={busy || (!c.enabled && (keyMissing || (c.needs_ack && !ack)))} aria-label={`${c.label} を入れる`} data-testid="connector-enabled" onChange={(e) => toggle(e.target.checked)} />{c.enabled ? "入" : "切"}</label>
      </div>
      {keyMissing && (
        <div role="note" data-testid="connector-key-needed" className="mt-2 space-y-1.5 rounded-lg border border-amber-500/50 bg-amber-500/10 px-2 py-1.5 text-[11px] text-amber-900 dark:text-amber-300">
          <p>{c.key_help?.text ?? "鍵が要ります。鍵を入れると、入にできます。"}{c.key_help && <> <a href={c.key_help.url} target="_blank" rel="noopener noreferrer" className="break-all underline">鍵の作り方</a></>}</p>
          <div className="flex flex-wrap items-center gap-2">
            <input type="password" autoComplete="off" aria-label={`鍵の入力（必須）: ${c.label}`} className={`${input} w-48 text-zinc-900 dark:text-zinc-100`} value={key} onChange={(e) => setKey(e.target.value)} placeholder="鍵を入れる" data-testid="connector-key-inline" />
            <button type="button" className={btn} disabled={!key || m.setKey.isPending} data-testid="connector-key-inline-save" onClick={() => m.setKey.mutate({ id: c.id, value: key }, { onSuccess: () => { setKey(""); toast("暗号化して保存しました。「入」にできます", "success"); }, onError: err })}>鍵を保存</button>
          </div>
        </div>
      )}
      {c.key_required && c.has_key && !c.enabled && <p role="note" data-testid="connector-key-ready" className="mt-2 rounded-lg border border-emerald-500/50 bg-emerald-500/10 px-2 py-1 text-[11px] text-emerald-900 dark:text-emerald-300">鍵が入っています。右上のスイッチで「入」にできます。</p>}
      {c.needs_ack && !c.enabled && (
        <label className="mt-2 flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/5 p-2 text-[11px]" data-testid="connector-ack">
          <input type="checkbox" className="mt-0.5" checked={ack} onChange={(e) => setAck(e.target.checked)} />
          <span>利用条件が未確認だと分かったうえで入れます（公式の資料で確かめられていません）。</span></label>
      )}
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <Bar label="今日の件数" used={c.usage.items} max={c.daily_items} unit="件" testId="connector-usage-items" />
        <Bar label="今日の通信量" used={c.usage.mb} max={c.daily_mb} unit="MB" testId="connector-usage-mb" />
      </div>
      {c.budget_stop && c.enabled && <p role="alert" data-testid="connector-budget-stop" className="mt-2 rounded-lg border border-amber-500/50 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-900 dark:text-amber-300">止めています: {c.budget_stop.reason}（{when(c.budget_stop.at)}）</p>}
      <p className="mt-1 break-words text-[11px] text-zinc-500" data-testid="connector-last">
        {c.last ? `最後: ${when(c.last.at)} · ${c.last.error ? `失敗（${c.last.error}）` : c.last.skipped ? `見送り（${c.last.skipped}）` : `${c.last.count} 件`}` : c.adapted ? "実績は取得先の一覧で見られます" : "まだ取っていません"}</p>
      {open && (
        <div className="mt-3 space-y-3 border-t border-zinc-200 pt-3 dark:border-zinc-700" data-testid="connector-detail">
          <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-[11px] sm:grid-cols-2" data-testid="connector-terms">
            <div><dt className="text-zinc-400">ライセンス</dt><dd className="break-words">{c.terms.license}</dd></div>
            <div><dt className="text-zinc-400">保存</dt><dd className="break-words">{c.terms.storage}</dd></div>
            <div><dt className="text-zinc-400">再配布</dt><dd>{REDIST[c.terms.redistribution] ?? c.terms.redistribution}</dd></div>
            <div><dt className="text-zinc-400">レート</dt><dd className="break-words">{c.terms.rate}</dd></div>
            <div className="sm:col-span-2"><dt className="text-zinc-400">注意</dt><dd className="break-words">{c.terms.notes}</dd></div>
            <div><dt className="text-zinc-400">公式の利用規約</dt><dd><a href={c.terms.tos_url} target="_blank" rel="noopener noreferrer" className="break-all underline">{c.terms.tos_url}</a></dd></div>
            <div><dt className="text-zinc-400">確かめた日</dt><dd className="num">{c.terms.checked_at}</dd></div>
          </dl>
          <div className="flex flex-wrap items-end gap-2 text-[11px]">
            <label className="flex flex-col gap-0.5">取得の間隔（分）<input className={`${input} w-24`} inputMode="numeric" value={every} onChange={(e) => setEvery(e.target.value)} data-testid="connector-interval" /></label>
            <label className="flex flex-col gap-0.5">1 日の件数<input className={`${input} w-24`} inputMode="numeric" value={items} onChange={(e) => setItems(e.target.value)} data-testid="connector-daily-items" /></label>
            <label className="flex flex-col gap-0.5">1 日の通信量（MB）<input className={`${input} w-24`} inputMode="numeric" value={mb} onChange={(e) => setMb(e.target.value)} data-testid="connector-daily-mb" /></label>
            <button type="button" className={btn} disabled={busy} onClick={saveBudget} data-testid="connector-save-budget">予算を保存</button>
          </div>
          {Object.keys(c.settings).length > 0 && (
            <div className="space-y-2" data-testid="connector-settings">
              {Object.entries(c.settings).map(([k, v]) => (
                <label key={k} className="flex flex-col gap-0.5 text-[11px]">{settingLabel(c.id, k)}
                  {typeof v === "boolean"
                    ? <input type="checkbox" className="h-5 w-5" checked={(draft[k] ?? String(v)) === "true"} onChange={(e) => setDraft({ ...draft, [k]: String(e.target.checked) })} />
                    : k === "sites" || k === "pages"
                      ? <textarea className={`${input} h-20 py-1`} value={draft[k] ?? toText(v)} onChange={(e) => setDraft({ ...draft, [k]: e.target.value })} />
                      : <input className={`${input} w-full`} value={draft[k] ?? toText(v)} onChange={(e) => setDraft({ ...draft, [k]: e.target.value })} />}
                </label>
              ))}
              <button type="button" className={btn} disabled={busy || Object.keys(draft).length === 0} onClick={saveSettings} data-testid="connector-save-settings">設定を保存</button>
            </div>
          )}
          {c.id === "sitemap" && <SitemapSuggestions sites={(c.settings.sites as { name: string; url: string }[]) ?? []} onAdd={(row) => m.patch.mutate({ id: c.id, body: { settings: { sites: [...((c.settings.sites as { name: string; url: string }[]) ?? []), row] } } }, { onSuccess: () => toast("サイトを足しました（入にすると取り始めます）", "success"), onError: err })} />}
          {c.has_key_option && (
            <div className="flex flex-wrap items-center gap-2 text-[11px]" data-testid="connector-key">
              <span className="text-zinc-500">{c.key_required ? "鍵（必須）" : "鍵（任意）"}: {c.has_key ? "入っています" : c.key_required ? "なし（鍵が入るまで動きません）" : "なし（低いレートで取ります）"}</span>
              <input type="password" autoComplete="off" aria-label={`${c.label} の鍵`} className={`${input} w-48`} value={key} onChange={(e) => setKey(e.target.value)} placeholder="鍵を入れる" />
              <button type="button" className={btn} disabled={!key || m.setKey.isPending} onClick={() => m.setKey.mutate({ id: c.id, value: key }, { onSuccess: () => { setKey(""); toast("暗号化して保存しました", "success"); }, onError: err })}>保存</button>
              {c.has_key && <button type="button" className={btn} onClick={() => m.delKey.mutate(c.id, { onError: err })}>消す</button>}
            </div>
          )}
          {c.id.startsWith("ndl_") && <PurgeSection />}
          {!c.adapted && c.scheduled && (
            <button type="button" className={btn} disabled={!c.enabled || m.run.isPending} data-testid="connector-run"
              onClick={() => m.run.mutate(c.id, { onSuccess: (r) => toast(r.ran ? `${r.count} 件を取りました（保存は次のまとめ書き）` : r.reason, r.ran && !r.error ? "success" : "error"), onError: err })}>{m.run.isPending ? "取っています…" : "いま取る"}</button>
          )}
        </div>
      )}
    </li>
  );
}

/** 取得先の管理 → connector。収集の種類ごとの入・切・予算・今日の使用・利用条件・鍵、保存の段（L0〜L4）の数、昇格の規則。 */
export function ConnectorsPanel() {
  const q = useConnectors();
  const m = useConnectorMutations();
  const toast = useToasts((s) => s.show);
  if (q.isError) return <p role="alert" className="text-xs">connector を読み込めませんでした。</p>;
  if (!q.data) return <p className="text-xs text-zinc-500">読み込んでいます…</p>;
  const d = q.data;
  const total = (tier: string) => Object.values(d.tiers).reduce((n, row) => n + (row[tier] ?? 0), 0);
  const rules: [string, string][] = [["channel", "チャンネルに合う"], ["hot", "ホットトピックを含む"], ["watch", "監視のThingsを含む"], ["surge", "スターの急増"], ["derivative", "監視のモデルの派生版"]];
  return (
    <section aria-label="connector" className="space-y-3" data-testid="connectors-panel">
      <p className="text-xs leading-relaxed text-zinc-500">
        収集の種類ごとに、取得の間隔・1 日の件数・1 日の通信量（予算）・鍵・利用条件を持ちます。予算を超えると止まり、診断に出ます。新しい connector は切で始まり、利用条件が未確認のものは確認の明示が要ります。{d.rest && " いまはお休みモードです。"}
      </p>
      <div className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-700" data-testid="connector-tiers">
        <p className="font-semibold">保存の段</p>
        <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-[11px]">{Object.entries(d.tier_labels).map(([t, l]) => <li key={t}><span className="text-zinc-500">{l}</span> <span className="num font-medium" data-testid={`connector-tier-${t}`}>{total(t).toLocaleString()}</span></li>)}</ul>
        <p className="mt-2 font-semibold">昇格の規則（L0・L1 → L2。理由と時刻を残します）</p>
        <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">{rules.map(([k, l]) => (
          <label key={k} className="flex min-h-11 items-center gap-1 text-[11px]"><input type="checkbox" checked={Boolean(d.promotion[k])} data-testid={`connector-rule-${k}`}
            onChange={(e) => m.promotion.mutate({ [k]: e.target.checked }, { onError: (er) => toast(er instanceof Error ? er.message : "できませんでした", "error") })} />{l}</label>))}</div>
      </div>
      <ul className="space-y-2" data-testid="connector-list">
        {d.connectors.map((c) => <ConnectorCard key={c.id} c={c} />)}
      </ul>
    </section>
  );
}
