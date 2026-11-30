import { Toggle } from "../models/formControls";
import { useDiagnostics } from "../../api/diag";
import type { AnalysisSettings } from "../../api/news";
import { Card, field, primary } from "./settingsUi";

const label = "block text-xs text-zinc-500";
const num = (v: string, low: number, high: number, fallback: number) => Math.max(low, Math.min(high, Number(v) || fallback));

/** 分析用の取り出し。普段は入／切と状態だけ見せ、数値の調整はエキスパートの中に畳む（UI は普段使うものだけ）。
 *  ゲートウェイが使えない環境（QNAP など）では働かない。ゲートウェイの前景（チャット・開発）が動いている間は走らず、来たら譲る。 */
export function AnalysisCard({ value, onChange, gatewayReady, disabled, onSave, canSave }: {
  value: AnalysisSettings; onChange: (a: AnalysisSettings) => void; gatewayReady: boolean; disabled: boolean; onSave: () => void; canSave: boolean;
}) {
  const diag = useDiagnostics();
  const info = diag.data?.llm.analysis;
  const set = (patch: Partial<AnalysisSettings>) => onChange({ ...value, ...patch });
  return (
    <Card id="news-analysis" title="分析用の取り出し" hint="ControlDeck のモデルが空いているときに、記事の物と関係の取り出しをまとめて行います。ControlDeck のチャット・開発が動いている間は走らず、始まったら譲ります。">
      <Toggle label="空いているときにまとめて取り出す" hint={gatewayReady ? "入にすると、ふだんの下ごしらえは訳・話題・概要だけになります" : "ゲートウェイを使う設定のときだけ働きます（いまは働きません）"} value={value.enabled} disabled={disabled} onChange={(on) => set({ enabled: on })} />
      {info && (
        <p className="num text-xs text-zinc-500" role="status" data-testid="analysis-status">
          {info.active ? "働いています" : "働いていません"} · 待っている記事 {info.waiting} 件 · 今日 走った {info.runs} 回・見送った {info.skip} 回・譲った {info.yield} 回・載せ替えた {info.loaded} 回・取り出せた記事 {info.done} 件
          {info.verify && ` · 判定 yes ${info.verdict_yes ?? 0}・partial ${info.verdict_partial ?? 0}・no ${info.verdict_no ?? 0}・足した関係 ${info.rel_added ?? 0}`}
          {` · 呼び出し ①${info.calls1 ?? 0}回/${Math.round((info.ms1 ?? 0) / 1000)}秒${info.relation_pass ? ` ②${info.calls2 ?? 0}回/${Math.round((info.ms2 ?? 0) / 1000)}秒` : ""}${info.verify ? ` ③${info.calls3 ?? 0}回/${Math.round((info.ms3 ?? 0) / 1000)}秒` : ""}`}
        </p>
      )}
      <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid="analysis-expert">
        <summary className="min-h-11 cursor-pointer content-center text-xs font-medium text-accent-700 dark:text-accent-300">詳細（エキスパート）</summary>
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          <label className={`${label} sm:col-span-2`}>モデル（ゲートウェイのモデル名）
            <input aria-label="分析のモデル" value={value.model} disabled={disabled} spellCheck={false} autoComplete="off" onChange={(e) => set({ model: e.target.value })} className={`${field} mt-1 w-full font-mono text-xs`} /></label>
          <label className={label}>1 回の記事数（1〜10）
            <input type="number" min={1} max={10} aria-label="分析の 1 回の記事数" value={value.batch} disabled={disabled} onChange={(e) => set({ batch: num(e.target.value, 1, 10, 2) })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>同時に流す本数（1〜32）
            <input type="number" min={1} max={32} aria-label="分析の同時数" value={value.parallel} disabled={disabled} onChange={(e) => set({ parallel: num(e.target.value, 1, 32, 8) })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>1 回の最大の記事数（1〜20000）
            <input type="number" min={1} max={20000} aria-label="分析の 1 回の最大の記事数" value={value.max_per_run} disabled={disabled} onChange={(e) => set({ max_per_run: num(e.target.value, 1, 20000, 2000) })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>送る本文の文字数（400〜20000）
            <input type="number" min={400} max={20000} aria-label="分析で送る本文の文字数" value={value.lead_chars} disabled={disabled} onChange={(e) => set({ lead_chars: num(e.target.value, 400, 20000, 7000) })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>モデルを載せ替える前に空ける時間（分。1〜1440）
            <input type="number" min={1} max={1440} aria-label="分析の空きの分" value={value.idle_minutes} disabled={disabled || !value.swap_when_idle} onChange={(e) => set({ idle_minutes: num(e.target.value, 1, 1440, 10) })} className={`${field} mt-1 w-full`} /></label>
          <Toggle label="空いて久しければモデルを載せ替える" hint="切にすると、モデルが載っているときだけ走ります" value={value.swap_when_idle} disabled={disabled} onChange={(on) => set({ swap_when_idle: on })} />
          <Toggle label="関係を全文で判定する" hint="入（既定）: 取り出した関係を記事の全文と照らし、述べられているものだけを文脈に出します（正しくないものは消さず、薄く保存）。切にすると今までどおり" value={value.verify} disabled={disabled} onChange={(on) => set({ verify: on })} />
          <Toggle label="判定のついでに、漏れた関係を足す" hint="入（既定）: 判定と同じ 1 回で、本文にあるのに無い関係を足させます（軽い）" value={value.verify_add} disabled={disabled || !value.verify} onChange={(on) => set({ verify_add: on })} />
          <Toggle label="関係を重く見た追加の取り出し" hint="切（既定）: 関係だけをもう 1 回取り出して増やします。58 記事で約 2 分と重いので、足すモードで足りなければ入にします" value={value.relation_pass} disabled={disabled} onChange={(on) => set({ relation_pass: on })} />
          <Toggle label="モデルの思考を使う" hint="切（既定）が実測で最良です" value={value.thinking} disabled={disabled} onChange={(on) => set({ thinking: on })} />
        </div>
      </details>
      <button type="button" onClick={onSave} disabled={!canSave} className={primary}>保存</button>
    </Card>
  );
}
