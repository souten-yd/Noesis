import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { mergeDraft, same } from "../settings/draft";
import { useSaveEntry } from "../settings/saveBar";
import { Toggle } from "../models/formControls";
import { useDeleteOpenRouterKey, useNewsChannels, useNewsSettings, useOpenRouterKey, useRunDigest, useSaveChannels, useSaveNewsSettings, useSaveOpenRouterKey, type NewsRuntimeSettings } from "../../api/news";
import { useToasts } from "../../stores";
import { Card, field, ghost, primary, ExpertBlock } from "./settingsUi";
import { GatewayCard } from "./GatewayCard";
import { AnalysisCard } from "./AnalysisCard";

const label = "block text-xs text-zinc-500";
type ReadFrom = "claims" | "measurements";
const READ_LABEL: Record<ReadFrom, string> = { claims: "今まで（claims）", measurements: "測定の表" };
/** まとめ書きの間隔の選択肢（settings.FLUSH_CHOICES と同じ） */
const FLUSH_CHOICES = [{ v: 5, t: "5 分" }, { v: 15, t: "15 分" }, { v: 30, t: "30 分" }, { v: 60, t: "1 時間（既定）" }, { v: 180, t: "3 時間" }, { v: 360, t: "6 時間" }, { v: 720, t: "12 時間" }, { v: 1440, t: "24 時間" }];
const withCurrent = (list: number[], cur: number) => (list.includes(cur) ? list : [...list, cur].sort((a, b) => a - b));
const REST_MODES: Record<string, string> = { keep_memory: "集め続けてメモリに保持", stop_all: "集める・分析・保存をすべて休む", flush_at_limit: "集め続けて上限のときだけ一括で保存" };
const PURPOSE_LABEL: Record<string, string> = { prep: "下ごしらえ", digest: "まとめ", gist: "一言要約", card: "知識カード", trend: "傾向の解説", resolve: "名寄せの判定", backfill: "夜の後回し" };
const QUOTA_ORDER = ["prep", "gist", "digest", "card", "trend", "resolve", "spare"];
const isPaid = (name: string) => name.trim() !== "" && !name.trim().endsWith(":free") && !name.startsWith("gateway:");

/** 有料のモデルを選んだときの注意（無料は :free で終わる）。 */
function PaidNote({ names }: { names: string[] }) {
  const paid = names.filter(isPaid);
  if (paid.length === 0) return null;
  return <p role="alert" data-testid="paid-warning" className="rounded-lg border border-amber-500/50 bg-amber-500/10 px-3 py-2 text-xs font-medium text-amber-900 dark:text-amber-300">有料のモデル（{paid.join("、")}）が入っています。使うたびに OpenRouter の残高が減ります。無料のモデルは名前が :free で終わります。</p>;
}

/** OpenRouter のモデル名の入力（無料のモデルは :free で終わる）。一覧は取らない（Noesisは外へ余計に通信しない）。 */
function ModelInput({ name, value, disabled, onChange }: { name: string; value: string; disabled: boolean; onChange: (v: string) => void }) {
  return <input aria-label={name} value={value} disabled={disabled} spellCheck={false} autoComplete="off" onChange={(e) => onChange(e.target.value)} className={`${field} mt-1 w-full font-mono text-xs`} placeholder="例: provider/model:free" />;
}

/** OpenRouter の鍵。入れた値は画面に残さず（送ったら入力欄を空にする）、サーバーも本文を返さない。入っているかだけを見せる。 */
export function KeyCard() {
  const status = useOpenRouterKey();
  const save = useSaveOpenRouterKey();
  const remove = useDeleteOpenRouterKey();
  const toast = useToasts((s) => s.show);
  const qc = useQueryClient();
  const synced = () => void qc.invalidateQueries({ queryKey: ["ai"] });      // 「AI」の鍵の注意書きも追いつかせる
  const [value, setValue] = useState("");
  const set = status.data?.set === true;
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "保存できませんでした", "error");
  const commit = () => save.mutate(value.trim(), { onSuccess: () => { setValue(""); synced(); toast("鍵を保存しました", "success"); }, onError: fail });
  return (
    <Card id="news-key" title="OpenRouter の鍵" hint="下ごしらえとまとめに使う無料の LLM（OpenRouter）の鍵です。暗号化してこの機器にだけ保存し、画面・ログには出しません。鍵が無くても、取得と閲覧は動きます。">
      <p className="text-xs" data-testid="key-status" role="status">
        {status.isLoading ? "確認中…" : set ? <span className="font-semibold text-emerald-700 dark:text-emerald-400">鍵は入っています（本文は表示しません）</span> : <span className="font-semibold text-amber-700 dark:text-amber-400">鍵は未設定です（下ごしらえとまとめは止まっています）</span>}
      </p>
      <form onSubmit={(e) => { e.preventDefault(); if (value.trim()) commit(); }} className="flex flex-wrap items-end gap-2">
        <label className={`${label} min-w-0 flex-1`}>{set ? "鍵を入れ直す" : "鍵を入れる"}
          <input type="password" name="openrouter-key" aria-label="OpenRouter の鍵" autoComplete="new-password" spellCheck={false} value={value} onChange={(e) => setValue(e.target.value)} className={`${field} mt-1 w-full font-mono text-xs`} /></label>
        <button type="submit" disabled={!value.trim() || save.isPending} className={primary}>{save.isPending ? "保存中…" : "鍵を保存"}</button>
        {set && <button type="button" disabled={remove.isPending} onClick={() => remove.mutate(undefined, { onSuccess: () => { synced(); toast("鍵を消しました", "success"); }, onError: fail })} className={`${ghost} text-red-600`}>鍵を消す</button>}
      </form>
    </Card>
  );
}

/** 実行時の設定のカード。show に出すカードの id を渡す（項目の画面ごとに必要なカードだけ。保存の下書きは同じ）。 */
export function NewsRuntimeCards({ show }: { show: string[] }) {
  const on = (id: string) => show.includes(id);
  const { data } = useNewsSettings();
  const channels = useNewsChannels();
  const save = useSaveNewsSettings();
  const saveChannels = useSaveChannels();
  const runDigest = useRunDigest();
  const qc = useQueryClient();
  const [split, setSplit] = useState(false);
  const toast = useToasts((s) => s.show);
  const canEdit = true;      // Noesisの利用者はすべて管理者
  // 下書き（draft）と、それを作った元のサーバーの値（base）。サーバーの値が変わっても、触った欄はそのまま（上の入切で下の入力が消えないように）
  const [form, setForm] = useState<{ base: NewsRuntimeSettings; draft: NewsRuntimeSettings } | null>(null);
  const [every, setEvery] = useState<{ base: string; draft: string } | null>(null);
  useEffect(() => { if (data) setForm((f) => ({ base: data.settings, draft: f ? mergeDraft(f.base, f.draft, data.settings) : data.settings })); }, [data]);
  useEffect(() => {
    if (!channels.data) return;
    const next = String(channels.data.interval_minutes);
    setEvery((f) => ({ base: next, draft: f ? mergeDraft(f.base, f.draft, next) : next }));
  }, [channels.data]);
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "保存できませんでした", "error");
  const draft = form?.draft;
  const dirty = !!form && !!every && (!same(form.base, form.draft) || every.base !== every.draft);
  useSaveEntry("news-runtime", 0, {
    dirty, busy: save.isPending || saveChannels.isPending,
    blocked: draft && Object.values(draft.llm.quota).reduce((a, b) => a + b, 0) > draft.llm.daily_limit ? "割り当ての合計が 1 日の上限を超えているので保存できません" : "",
    save: async () => {
      if (!form || !every || !channels.data) return;
      if (!same(form.base, form.draft)) {
        const r = await save.mutateAsync(form.draft);
        setForm({ base: r.settings, draft: r.settings });
        void qc.invalidateQueries({ queryKey: ["ai"] });      // 同じ settings.json を見ている「AI」の画面も追いつかせる
      }
      if (every.base !== every.draft) {
        await saveChannels.mutateAsync({ channels: channels.data.channels, archive_keep: channels.data.archive_keep, interval_minutes: Number(every.draft) });
        setEvery({ base: every.draft, draft: every.draft });
      }
    },
    reset: () => { setForm((f) => f && { base: f.base, draft: f.base }); setEvery((f) => f && { base: f.base, draft: f.base }); setSplit(false); },
  });
  if (!data || !draft || !every || !channels.data) return null;
  const weekdays = data.weekdays;
  const set = (patch: Partial<NewsRuntimeSettings>) => setForm((f) => f && { base: f.base, draft: { ...f.draft, ...patch } });
  const interval = every.draft;
  const make = (period: "daily" | "weekly") => runDigest.mutate(period, {
    onSuccess: (r) => toast(r.error && !r.body ? `まとめを作りませんでした: ${r.error}` : r.fallback ? "LLM が使えなかったので、見出しの一覧のまとめを作りました" : "まとめを作りました", r.error && !r.body ? "error" : "success"),
    onError: fail,
  });
  const dis = !canEdit;
  const stats = data.llm_stats;
  // 3 つの用途のモデルが違う・利用者が分けると決めた・代表の欄が出ない（AONEXIS だけ）ときは、用途ごとの欄を出す。保存済みの値で見る（打つ途中で欄が消えないように）
  const saved = data.settings.llm;
  const separate = split || saved.prep_model !== saved.digest_model || saved.prep_model !== saved.gist_model || (saved.gateway.enabled && saved.gateway.only);
  const num = (v: string, low: number, high: number, fallback: number) => Math.max(low, Math.min(high, Number(v) || fallback));
  return (
    <>
      {on("news-update") && (
      <Card id="news-update" title="更新のタイミング" hint="ニュースのページを取りに行く間隔を決めます。まとめを作る時刻と取得しない時間帯は「動く時間」で決めます。">
        <label className={label}>ニュースのページの取得の間隔（分。15〜360）
          <input type="number" aria-label="取得の間隔" min={15} max={360} value={interval} disabled={dis} onChange={(e) => setEvery((f) => f && { base: f.base, draft: e.target.value })} className={`${field} mt-1 w-full sm:w-40`} /></label>
        <p className="text-xs text-zinc-500" data-testid="digest-times">まとめを作る時刻: 日刊 {data.settings.digest_daily.time}・週刊 {weekdays[data.settings.digest_weekly.weekday]}曜 {data.settings.digest_weekly.time}
          <Link to="/settings/rest#news-digest" className={`${ghost} mt-2 flex w-fit items-center`}>動く時間で変える ›</Link></p>
      </Card>
      )}

      {on("news-quiet") && (
      <Card id="news-quiet" title="取得しない時間帯" hint="この間は記事を取りに行きません。時刻はサーバーの地域の時刻です。">
        <div className="space-y-2">
          <Toggle label="取得しない時間帯を決める" hint="この間は記事を取りに行きません（まとめの時刻には影響しません）" value={draft.quiet.enabled} disabled={dis} onChange={(on) => set({ quiet: { ...draft.quiet, enabled: on } })} />
          {draft.quiet.enabled && (
            <div className="grid grid-cols-2 gap-2">
              <label className={label}>開始<input type="time" aria-label="取得しない時間帯の開始" value={draft.quiet.start} disabled={dis} onChange={(e) => set({ quiet: { ...draft.quiet, start: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
              <label className={label}>終わり<input type="time" aria-label="取得しない時間帯の終わり" value={draft.quiet.end} disabled={dis} onChange={(e) => set({ quiet: { ...draft.quiet, end: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
            </div>
          )}
        </div>
      </Card>
      )}

      {on("news-digest") && (
      <Card id="news-digest" title="日刊・週刊のまとめ" hint="まとめを作る時刻です。時刻はサーバーの地域の時刻です。まとめを作るかどうかは「AI」で決めます。">
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-2">
            <label className={label}>日刊の時刻
              <input type="time" aria-label="日刊の時刻" value={draft.digest_daily.time} disabled={dis} onChange={(e) => set({ digest_daily: { ...draft.digest_daily, time: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
          </div>
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <label className={label}>週刊の曜日
                <select aria-label="週刊の曜日" value={draft.digest_weekly.weekday} disabled={dis} onChange={(e) => set({ digest_weekly: { ...draft.digest_weekly, weekday: Number(e.target.value) } })} className={`${field} mt-1 w-full`}>
                  {weekdays.map((w, i) => <option key={w} value={i}>{w}曜日</option>)}</select></label>
              <label className={label}>週刊の時刻
                <input type="time" aria-label="週刊の時刻" value={draft.digest_weekly.time} disabled={dis} onChange={(e) => set({ digest_weekly: { ...draft.digest_weekly, time: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={() => make("daily")} disabled={runDigest.isPending} className={ghost}>今すぐ日刊のまとめを作る</button>
          <button type="button" onClick={() => make("weekly")} disabled={runDigest.isPending} className={ghost}>今すぐ週刊のまとめを作る</button>
          {runDigest.isPending && <span role="status" className="text-xs text-zinc-500">作っています…</span>}
        </div>
      </Card>
      )}

      {on("news-rest") && (
      <Card id="news-rest" title="ディスクを休ませる時間" hint="決めた時間帯は、ディスクへの書き込みを止めて機器を休ませます。既定は切です。">
        <Toggle label="ディスクを休ませる時間を使う" value={draft.rest.enabled} disabled={dis} onChange={(on) => set({ rest: { ...draft.rest, enabled: on } })} />
        {data.rest_state?.active && <p role="status" data-testid="rest-active" className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs font-medium text-amber-800 dark:text-amber-300">いま休ませています{data.rest_state.ends_at ? `（${data.rest_state.ends_at.slice(11, 16)} まで）` : ""}</p>}
        {draft.rest.enabled && <>
          <div className="grid grid-cols-2 gap-2">
            <label className={label}>開始<input type="time" aria-label="休ませる開始" value={draft.rest.start} disabled={dis} onChange={(e) => set({ rest: { ...draft.rest, start: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
            <label className={label}>終わり<input type="time" aria-label="休ませる終わり" value={draft.rest.end} disabled={dis} onChange={(e) => set({ rest: { ...draft.rest, end: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
          </div>
          <fieldset className="space-y-1.5">
            <legend className="text-xs font-medium text-zinc-500">休んでいる間の動き</legend>
            {(Object.entries(data.rest_modes ?? REST_MODES) as [NewsRuntimeSettings["rest"]["mode"], string][]).map(([id, text]) => (
              <label key={id} className="flex min-h-11 items-center gap-3 rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-700">
                <input type="radio" name="rest-mode" checked={draft.rest.mode === id} disabled={dis} onChange={() => set({ rest: { ...draft.rest, mode: id } })} className="h-4 w-4 shrink-0" />
                <span>{text}</span>
              </label>
            ))}
          </fieldset>
          <p className="rounded-lg border border-amber-500/40 px-3 py-2 text-xs leading-relaxed" data-testid="rest-warning">
            <b>停電などで電源が切れると、メモリにだけある分は消えます。</b>「メモリに保持」「上限のときだけ保存」では、休ませている間に集めた記事が保存されるのは、休みが明けたとき（または上限に達したとき）です。消えても、取得元に残っている記事は次の取得で取り直せます。休ませている間も、設定の保存やログインなど、あなたの操作は書き込みます。
          </p>
        </>}
      </Card>
      )}

      {on("news-storage") && (
      <Card id="news-storage" title="保存のしかた" hint="記事を書き込む間隔と、古い記事の抜粋の圧縮、ログの出し方です。ふだんは既定のままで構いません。">
        <p className="num text-xs text-zinc-500" data-testid="storage-now">いまの設定: まとめ書き {FLUSH_CHOICES.find((c) => c.v === draft.storage.flush_minutes)?.t ?? `${draft.storage.flush_minutes} 分`}・抜粋の圧縮 {draft.storage.compress_years ? `${draft.storage.compress_years} 年より古い物` : "しない"}</p>
        <ExpertBlock testId="storage-expert">
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={label}>まとめ書きの間隔（ふだんの保存。長いほど書き込みが減ります）
            <select aria-label="まとめ書きの間隔" data-testid="flush-minutes" value={draft.storage.flush_minutes} disabled={dis}
              onChange={(e) => set({ storage: { ...draft.storage, flush_minutes: Number(e.target.value) } })} className={`${field} mt-1 w-full`}>
              {FLUSH_CHOICES.map((c) => <option key={c.v} value={c.v}>{c.t}</option>)}
            </select></label>
          <label className={label}>溜まった件数の上限（超えたら間隔を待たずに書く）
            <select aria-label="まとめ書きの件数の上限" data-testid="flush-max-items" value={draft.storage.max_items} disabled={dis}
              onChange={(e) => set({ storage: { ...draft.storage, max_items: Number(e.target.value) } })} className={`${field} mt-1 w-full`}>
              {withCurrent([200, 500, 1000, 2000, 5000], draft.storage.max_items).map((v) => <option key={v} value={v}>{v.toLocaleString("ja-JP")} 件</option>)}
            </select></label>
          <label className={label}>溜まった量の上限（メモリ。超えたら間隔を待たずに書く）
            <select aria-label="まとめ書きの容量の上限" data-testid="flush-max-mb" value={draft.storage.max_mb} disabled={dis}
              onChange={(e) => set({ storage: { ...draft.storage, max_mb: Number(e.target.value) } })} className={`${field} mt-1 w-full`}>
              {withCurrent([16, 32, 64, 128, 256, 512], draft.storage.max_mb).map((v) => <option key={v} value={v}>{v} MB</option>)}
            </select></label>
        </div>
        <label className={label}>古い記事の抜粋を圧縮する年数（0 は圧縮しない。圧縮した記事は検索の対象が題・概要・Thingsだけになります）
          <input type="number" min={0} max={30} aria-label="圧縮する年数" data-testid="compress-years" value={draft.storage.compress_years} disabled={dis}
            onChange={(e) => set({ storage: { ...draft.storage, compress_years: num(e.target.value, 0, 30, 1) } })} className={`${field} mt-1 w-full sm:w-1/2`} /></label>
        <label className={label}>データの取り込みの大きさの上限（MB。16〜1048576。「データの移行」の取り込みで使う）
          <input type="number" min={16} max={1048576} aria-label="取り込みの大きさの上限" data-testid="import-max-mb" value={draft.storage.import_max_mb} disabled={dis}
            onChange={(e) => set({ storage: { ...draft.storage, import_max_mb: num(e.target.value, 16, 1048576, 2048) } })} className={`${field} mt-1 w-full sm:w-1/2`} /></label>
        <Toggle label="ログをファイルにも書く（再起動で効く）" hint="既定は切（ログはメモリだけ）。書くと書き込みが増えます" value={draft.storage.log_file} disabled={dis} onChange={(on) => set({ storage: { ...draft.storage, log_file: on } })} />
        <Toggle label="アクセスのログを出す（再起動で効く）" hint="既定は切" value={draft.storage.access_log} disabled={dis} onChange={(on) => set({ storage: { ...draft.storage, access_log: on } })} />
          </ExpertBlock>
      </Card>
      )}

      {on("news-body") && (
      <Card id="news-body" title="本文の取り出し" hint="重要な記事から、記事のページの本文を取り出して圧縮して保存します（robots.txt を守り、有料・ロボット確認・ログインの記事は取りません。取れなかった記事は二度と試しません）。本文はここでは表示せず、下ごしらえ（LLM）の入力と検索の質に使います。">
        <Toggle label="本文を取り出す" hint="切にすると、取り出しを止めます（保存済みの本文は残ります）" value={draft.body.enabled} disabled={dis} onChange={(on) => set({ body: { ...draft.body, enabled: on } })} />
        <p className="text-xs text-zinc-500" data-testid="body-limits-now">いまの上限: 1 日 {draft.body.per_day.toLocaleString()} 件・1 分 {draft.body.per_minute} 件まで</p>
        <ExpertBlock testId="body-limits-expert">
          <div className="mt-2 grid gap-3 sm:grid-cols-2">
            <label className={label}>1 日の件数の上限（件。取れなかった試行も数えます）
              <input type="number" min={0} max={5000} aria-label="本文の取り出しの 1 日の件数" data-testid="body-per-day" value={draft.body.per_day} disabled={dis}
                onChange={(e) => set({ body: { ...draft.body, per_day: num(e.target.value, 0, 5000, 2000) } })} className={`${field} mt-1 w-full`} /></label>
            <label className={label}>1 分の件数の上限（件）
              <input type="number" min={1} max={60} aria-label="本文の取り出しの 1 分の件数" data-testid="body-per-minute" value={draft.body.per_minute} disabled={dis}
                onChange={(e) => set({ body: { ...draft.body, per_minute: num(e.target.value, 1, 60, 6) } })} className={`${field} mt-1 w-full`} /></label>
            <label className={label}>分析が本文を待つ時間（時間。0 なら待たない。過ぎたら題と抜粋で分析します）
              <input type="number" min={0} max={72} aria-label="分析が本文を待つ時間" data-testid="body-analysis-wait" value={draft.body.analysis_wait_hours} disabled={dis}
                onChange={(e) => set({ body: { ...draft.body, analysis_wait_hours: num(e.target.value, 0, 72, 6) } })} className={`${field} mt-1 w-full`} /></label>
          </div>
          <p className="mt-2 text-xs leading-relaxed text-zinc-500">既定は 1 日 600 件（新着は 1 日 約 800 件で、重要なものから先に取ります）・1 分 6 件（同じサイトへは 3 秒あけます）。増やすほど取得先のサイトへの通信が増えます。</p>
        </ExpertBlock>
      </Card>
      )}

      {on("news-map") && draft.map && <Card id="news-map" title="知識の地図" hint="地図に出す点・線の数の上限です。普段は既定のままで構いません（画面が重いときは下げ、点が切れているときは上げます）。">
        <p className="text-xs text-zinc-500" data-testid="map-limits-now">いまの上限: 点 {draft.map.limits.nodes.toLocaleString()}・線 {draft.map.limits.edges.toLocaleString()}</p>
        <ExpertBlock testId="map-limits-expert">
          <div className="mt-2 grid gap-3 sm:grid-cols-2">
            {([["nodes", "全体の地図の点", 10, 100000], ["edges", "全体の地図の線", 10, 300000], ["isolated", "孤立した点（表示を選んだとき）", 0, 20000],
               ["community_nodes", "まとまりの中の点", 1, 100000], ["community_edges", "まとまりの中の線", 1, 300000]] as const).map(([k, name, lo, hi]) => (
              <label key={k} className={label}>{name}の上限（{lo.toLocaleString()}〜{hi.toLocaleString()}）
                <input type="number" min={lo} max={hi} aria-label={`${name}の上限`} data-testid={`map-limit-${k}`} value={draft.map!.limits[k]} disabled={dis}
                  onChange={(e) => set({ map: { ...draft.map!, limits: { ...draft.map!.limits, [k]: num(e.target.value, lo, hi, draft.map!.limits[k]) } } })} className={`${field} mt-1 w-full`} /></label>
            ))}
          </div>
          <p className="mt-2 text-xs leading-relaxed text-zinc-500">数が多いほど、読み込み・描画・操作が重くなります。目安は <code>./hub.sh map-bench</code> の実測（docs/ARCHITECTURE.md「地図の上限」）。点が 4,000 を超えると、動かしている間は線と名前を省きます。</p>
        </ExpertBlock>
      </Card>}

      {on("news-measure") && draft.measure && <Card id="news-measure" title="数値の取り出し（規則）と読む元" hint="本文の中の数値（性能・価格・日付つきの値）を拾う仕組みは 2 つあります。この欄はこの機械の設定です（PC の写しと QNAP は別々で、同期では写りません）。">
        <ul className="space-y-1 text-xs text-zinc-500" data-testid="measure-compare">
          <li><b>AI で拾う</b>（上の「AI を使う作業」の「数値の取り出し」）: 文章を読んで拾います。AI の呼び出しを使います。</li>
          <li><b>規則で拾う</b>（この欄）: 決まった形の値だけを拾います。AI は使いません。</li>
        </ul>
        <p className="text-xs text-zinc-500" data-testid="measure-now">いまの設定: 取り出し {draft.measure.extract_enabled ? "入" : "切"}・条件つきの比較は {READ_LABEL[draft.measure.read_compare]}・物のカードは {READ_LABEL[draft.measure.read_entity]} を読む</p>
        <ExpertBlock testId="measure-expert">
          <Toggle label="数値の取り出し（規則）" hint="取り込みの後に、LLM を使わない規則で数値を取り出します。" value={draft.measure.extract_enabled} disabled={dis}
            onChange={(on) => set({ measure: { ...draft.measure!, extract_enabled: on } })} />
          {([["read_compare", "条件つきの比較の読む元", "条件つきの比較（/metrics/compare）が読む元です。"], ["read_entity", "物のカード・変化と矛盾の読む元", "物のカードと、変化・矛盾の検出が読む元です。"]] as const).map(([k, name, hint]) => (
            <label key={k} className={label}>{name}
              <select aria-label={name} data-testid={`measure-${k}`} value={draft.measure![k]} disabled={dis}
                onChange={(e) => set({ measure: { ...draft.measure!, [k]: e.target.value as ReadFrom } })} className={`${field} mt-1 w-full`}>
                <option value="claims">今まで（取り出した主張 claims）</option>
                <option value="measurements">測定の表（measurements）</option>
              </select>
              <span className="mt-1 block text-[11px] text-zinc-500">{hint}</span></label>
          ))}
          <p className="text-xs leading-relaxed text-zinc-500" data-testid="measure-note">測定の表は条件が多く付きます。物への結び付けを誤ることがまれにあります。いつでも「今まで」へ戻せます（戻しても測定の表は消えません）。</p>
        </ExpertBlock>
      </Card>}

      {on("news-llm") && (
      <Card id="news-llm" title="用途ごとのモデルと上限" hint="作業の入・切と行き先、3 つまとめてのモデルは上の欄で決めます。ここでは用途ごとに分けるモデル・上限・まとめの重点を決めます。ニュースは公開情報なので、無料のモデル（名前が :free で終わる）をおすすめします。LLM に送るのは記事の題・抜粋・出どころだけです。">
        {!separate && (
          <p className="text-xs text-zinc-500">下ごしらえ・まとめ・一言要約のモデルは、上の「OpenRouter のモデル」で 3 つまとめて決めます。
            <button type="button" className={`${ghost} mt-2 block`} data-testid="split-models" onClick={() => setSplit(true)}>用途ごとに分ける</button></p>
        )}
        {separate && (
        <label className={label}>日刊・週刊のまとめのモデル
          <ModelInput name="まとめのモデル" value={draft.llm.digest_model} disabled={dis} onChange={(v) => set({ llm: { ...draft.llm, digest_model: v } })} /></label>
        )}
        <label className={label}>まとめの重点（必ず含めること。日本語で、1 行に 1 つ。1000 文字まで）
          <textarea aria-label="まとめの重点" data-testid="digest-focus" rows={4} maxLength={1000} value={draft.llm.digest_focus ?? ""} disabled={dis}
            placeholder={"例:\nAI 技術の最新動向\nAI モデルの最新動向"}
            onChange={(e) => set({ llm: { ...draft.llm, digest_focus: e.target.value } })} className={`${field} mt-1 h-auto w-full py-2`} /></label>
        <p className="text-[11px] text-zinc-500" data-testid="digest-focus-note">
          ここに書いた話題を、まとめの先頭に必ず入れます（その日の記事に無ければ「今日は該当なし」と書きます）。<b>この文も OpenRouter へ送られます</b>（まとめを作るときだけ）。未公開の情報は書かないでください。
          {(draft.llm.digest_focus ?? "").length > 0 && <span className="tabular-nums"> {draft.llm.digest_focus.length} / 1000 文字</span>}
        </p>
        <div className="space-y-2">
          <>
            {separate && <label className={label}>下ごしらえのモデル
              <ModelInput name="下ごしらえのモデル" value={draft.llm.prep_model} disabled={dis} onChange={(v) => set({ llm: { ...draft.llm, prep_model: v } })} /></label>}
            <div className="space-y-2" data-testid="model-chain">
              <p className={label}>次のモデル（失敗が続いたとき、上から順に切り替える。空でよい）</p>
              {draft.llm.fallback_models.map((m, i) => (
                <div key={i} className="flex items-center gap-2">
                  <span className="num w-5 shrink-0 text-xs text-zinc-500">{i + 2}</span>
                  <div className="min-w-0 flex-1"><ModelInput name={`${i + 2} 番目のモデル`} value={m} disabled={dis} onChange={(v) => set({ llm: { ...draft.llm, fallback_models: draft.llm.fallback_models.map((x, j) => (j === i ? v : x)) } })} /></div>
                  <button type="button" disabled={dis} aria-label={`${i + 2} 番目のモデルを消す`} onClick={() => set({ llm: { ...draft.llm, fallback_models: draft.llm.fallback_models.filter((_, j) => j !== i) } })} className={`${ghost} mt-1`}>消す</button>
                </div>
              ))}
              {draft.llm.fallback_models.length < 4 && <button type="button" disabled={dis} onClick={() => set({ llm: { ...draft.llm, fallback_models: [...draft.llm.fallback_models, ""] } })} className={ghost}>モデルを足す</button>}
              <p className="text-[11px] text-zinc-500">429（混み合い）・空の答え・検査落ちが直近 5 回で 3 回続いたら次のモデルへ移り、30 分後に 1 番目へ戻します。</p>
              {data.model_chain && data.model_chain.chain.length > 1 && <p className="num text-xs" role="status" data-testid="chain-status">いま使っているモデル: <span className="font-mono">{data.model_chain.current}</span>{data.model_chain.return_in_seconds !== null ? `（あと約 ${Math.ceil(data.model_chain.return_in_seconds / 60)} 分で 1 番目へ戻します）` : ""}</p>}
              <PaidNote names={[draft.llm.prep_model, ...draft.llm.fallback_models]} />
            </div>
            <label className={label}>1 回の取得で下ごしらえする上限（件。{data.prep_batch} 件で 1 回の呼び出し）
              <input type="number" min={1} max={200} aria-label="下ごしらえの上限" data-testid="prep-max" value={draft.llm.prep_max_per_run} disabled={dis}
                onChange={(e) => set({ llm: { ...draft.llm, prep_max_per_run: num(e.target.value, 1, 200, 1) } })} className={`${field} mt-1 w-28`} /></label>
          </>
        </div>
        {separate && <label className={label}>一言要約のモデル
          <ModelInput name="一言要約のモデル" value={draft.llm.gist_model} disabled={dis} onChange={(v) => set({ llm: { ...draft.llm, gist_model: v } })} /></label>}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={label}>1 日の呼び出しの上限（回。1〜5000）
            <input type="number" min={1} max={5000} aria-label="1 日の上限" data-testid="daily-limit" value={draft.llm.daily_limit} disabled={dis}
              onChange={(e) => set({ llm: { ...draft.llm, daily_limit: num(e.target.value, 1, 5000, 800) } })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>1 分の呼び出しの上限（回。1〜100）
            <input type="number" min={1} max={100} aria-label="1 分の上限" value={draft.llm.minute_limit} disabled={dis}
              onChange={(e) => set({ llm: { ...draft.llm, minute_limit: num(e.target.value, 1, 100, 15) } })} className={`${field} mt-1 w-full`} /></label>
        </div>
        <div className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-700" data-testid="llm-stats" role="status">
          <p className="num"><span className="font-semibold">今日の呼び出し {stats.total} / {stats.daily_limit} 回</span>
            <span className="text-zinc-500">（{Object.entries(stats.calls).map(([k, n]) => `${PURPOSE_LABEL[k] ?? k} ${n}`).join("・")}）</span></p>
          <p className="mt-1 text-zinc-500">失敗 {stats.failed} 回{stats.last_error ? ` · 直近の理由: ${stats.last_error}` : ""}。上限に近づくと止めて、次の日に回します。</p>
        </div>
        <p className="text-[11px] text-zinc-500">LLM が使えないときは、まとめを作りません（鍵が未設定のときも同じです）。</p>
      </Card>
      )}

      {on("news-budget") && (
      <Card id="news-budget" title="無料 LLM の予算と割り当て" hint="1 日の上限を、用途ごとに分けます。自分の割り当てを使い切った用途は予備から借り、予備も尽きたら翌日まで待ちます。割り当ての合計は 1 日の上限を超えられません。">
        <div className="grid gap-2 sm:grid-cols-2" data-testid="quota-grid">
          {QUOTA_ORDER.map((k) => (
            <label key={k} className={label}>{data.quota_labels?.[k] ?? k}（回）
              <input type="number" min={0} max={5000} aria-label={`${data.quota_labels?.[k] ?? k}の割り当て`} data-testid={`quota-${k}`} value={draft.llm.quota[k] ?? 0} disabled={dis}
                onChange={(e) => set({ llm: { ...draft.llm, quota: { ...draft.llm.quota, [k]: num(e.target.value, 0, 5000, 0) } } })} className={`${field} mt-1 w-full`} />
              <span className="num text-[11px] text-zinc-500">今日 {k === "spare" ? stats.spare_used : (stats.calls[k] ?? 0)} 回使用</span></label>
          ))}
        </div>
        {(() => {
          const sum = Object.values(draft.llm.quota).reduce((a, b) => a + b, 0);
          const over = sum > draft.llm.daily_limit;
          return <p role="status" data-testid="quota-sum" className={`num text-xs font-medium ${over ? "text-red-700 dark:text-red-400" : "text-zinc-600 dark:text-zinc-300"}`}>合計 {sum} / 1 日の上限 {draft.llm.daily_limit} 回{over ? "（上限を超えているので保存できません）" : ""}</p>;
        })()}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={label}>夜の始まり（時。0〜23）
            <input type="number" min={0} max={23} aria-label="夜の始まり" value={draft.llm.night_from} disabled={dis || !draft.llm.backfill_enabled}
              onChange={(e) => set({ llm: { ...draft.llm, night_from: num(e.target.value, 0, 23, 21) } })} className={`${field} mt-1 w-full`} /></label>
        </div>
        <p className="text-xs text-zinc-500">余った枠を夜に使うかどうかは、上の「AI を使う作業」の「夜の取り出し直し」で決めます（いまは{draft.llm.backfill_enabled ? "入" : "切"}）。</p>
        <p className="num text-xs text-zinc-500" data-testid="budget-leftover">今日使える後回しの残り {stats.leftover} 回（{stats.night_from} 時以降に使います。今日はすでに {stats.calls.backfill ?? 0} 回）</p>
      </Card>
      )}

      {on("news-gateway") && (
      <GatewayCard value={draft.llm.gateway} onChange={(g) => set({ llm: { ...draft.llm, gateway: g } })} chain={data.model_chain} disabled={dis} />
      )}

      {on("news-analysis") && (
      <AnalysisCard value={draft.llm.analysis} onChange={(a) => set({ llm: { ...draft.llm, analysis: a } })} gatewayReady={draft.llm.gateway.enabled && draft.llm.gateway.base_url.trim() !== ""} disabled={dis} />
      )}

    </>
  );
}
