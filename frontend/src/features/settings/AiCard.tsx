import { useEffect, useState } from "react";
import { AI_ROUTES, useAi, useSaveAi, type AiPatch } from "../../api/ai";
import { ErrorNote, LoadingRows } from "../../components/ui";
import { useToasts } from "../../stores";
import { Card, field, ghost } from "../news/settingsUi";

const switchClass = "h-6 w-6 shrink-0 disabled:opacity-40";

/** モデルの名前の入力。変えたときだけ保存のボタンが出る。 */
function ModelRow({ label, hint, value, testId, busy, onSave }: { label: string; hint: string; value: string; testId: string; busy: boolean; onSave: (v: string) => void }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  const changed = text.trim() !== value && text.trim() !== "";
  return (
    <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); if (changed) onSave(text.trim()); }}>
      <label className="block min-w-0 flex-1 basis-56 text-xs text-zinc-500">{label}
        <input value={text} data-testid={testId} aria-label={label} spellCheck={false} autoComplete="off" onChange={(e) => setText(e.target.value)} className={`${field} mt-1 w-full font-mono text-xs`} />
        <span className="mt-1 block text-[11px]">{hint}</span></label>
      {changed && <button type="submit" disabled={busy} className={`${ghost} mb-5`}>保存</button>}
    </form>
  );
}

/** 設定 → AI。まとめて止める・行き先・作業ごとの入切を 1 枚にまとめる。押したらその場で保存する。
 *  上限・予備のモデル・件数などの細かい値は「AI の細かい設定」（エキスパート）。 */
export function AiCard() {
  const q = useAi();
  const save = useSaveAi();
  const toast = useToasts((s) => s.show);
  if (q.isError) return <ErrorNote onRetry={() => void q.refetch()}>AI の設定を読み込めませんでした</ErrorNote>;
  if (!q.data) return <LoadingRows rows={3} />;
  const ai = q.data;
  const busy = save.isPending;
  const put = (patch: AiPatch) => save.mutate(patch, { onError: (e) => toast(e instanceof Error ? e.message : "保存できませんでした", "error") });
  const usesAonexis = ai.route !== "openrouter";
  const usesOpenRouter = ai.route !== "aonexis";
  const missing = [
    usesAonexis && !ai.aonexis.base_url && "AONEXIS の住所がまだ入っていません。AONEXIS とつなぐと、AONEXIS の側から設定されます。",
    usesOpenRouter && !ai.openrouter.key_set && "OpenRouter の鍵がまだ入っていません。下の欄で入れてください。",
  ].filter(Boolean) as string[];
  return (
    <>
      <Card id="ai-main" title="AI を使う" hint="切にすると、下の作業をすべて止めます。作業ごとの入・切は覚えておき、入に戻すと元どおり動きます。記事の取得と閲覧は止まりません。">
        <label className="flex min-h-11 items-center justify-between gap-3">
          <span className="text-[15px] font-semibold">{ai.paused ? "すべて止めています" : "使っています"}</span>
          <input type="checkbox" role="switch" aria-label="AI を使う" data-testid="ai-power" checked={!ai.paused} disabled={busy} onChange={(e) => put({ paused: !e.target.checked })} className={switchClass} />
        </label>
        <p className="num text-xs text-zinc-500" data-testid="ai-today">今日の呼び出し: AONEXIS {ai.today.aonexis} 回・OpenRouter {ai.today.openrouter} / {ai.today.openrouter_limit} 回{ai.today.failed > 0 ? `・失敗 ${ai.today.failed} 回` : ""}</p>
      </Card>

      <Card id="ai-route" title="どの AI を使うか">
        <div role="radiogroup" aria-labelledby="ai-route" className="grid gap-2 sm:grid-cols-2">
          {AI_ROUTES.map((r) => (
            <label key={r.id} className={`flex min-h-11 cursor-pointer items-start gap-3 rounded-xl border px-3 py-2.5 ${ai.route === r.id ? "border-accent-600 bg-accent-50 dark:border-accent-500 dark:bg-accent-600/15" : "border-zinc-200 dark:border-zinc-700"}`}>
              <input type="radio" name="ai-route" data-testid={`ai-route-${r.id}`} checked={ai.route === r.id} disabled={busy} onChange={() => put({ route: r.id })} className="mt-0.5 h-5 w-5 shrink-0" />
              <span className="min-w-0"><span className="block text-sm font-semibold">{r.title}</span><span className="block text-xs text-zinc-500">{r.hint}</span></span>
            </label>
          ))}
        </div>
        {missing.map((m) => <p key={m} role="status" data-testid="ai-missing" className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs font-medium text-amber-900 dark:text-amber-300">{m}</p>)}
        {usesAonexis && ai.aonexis.down_seconds != null && <p role="status" className="text-xs font-medium text-amber-800 dark:text-amber-300">AONEXIS につながらないため、あと約 {Math.floor(ai.aonexis.down_seconds / 60) + 1} 分は順番から外しています。</p>}
        {usesAonexis && <ModelRow label="AONEXIS のモデル" hint="auto なら AONEXIS に任せます" testId="ai-aonexis-model" value={ai.aonexis.model} busy={busy} onSave={(v) => put({ aonexis_model: v })} />}
        {usesOpenRouter && <ModelRow label="OpenRouter のモデル" hint="無料のモデルは名前が :free で終わります。それ以外は使うたびに残高が減ります" testId="ai-openrouter-model" value={ai.openrouter.model} busy={busy} onSave={(v) => put({ openrouter_model: v })} />}
      </Card>

      <Card id="ai-tasks" title="AI を使う作業">
        <ul className={`divide-y divide-zinc-200 dark:divide-zinc-800 ${ai.paused ? "opacity-60" : ""}`}>
          {ai.tasks.map((t) => (
            <li key={t.id}>
              <label className={`flex min-h-14 items-center justify-between gap-3 py-2 ${t.parent ? "pl-4" : ""}`}>
                <span className="min-w-0"><span className="block text-sm font-semibold">{t.label}</span>
                  <span className="block text-xs leading-snug text-zinc-500">{t.blocked ? `「${ai.tasks.find((x) => x.id === t.parent)?.label}」が切なので動きません` : t.description}</span></span>
                <input type="checkbox" role="switch" aria-label={t.label} data-testid={`ai-task-${t.id}`} checked={t.enabled} disabled={busy || t.blocked} onChange={(e) => put({ tasks: { [t.id]: e.target.checked } })} className={switchClass} />
              </label>
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}
