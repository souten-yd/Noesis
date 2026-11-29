import { useState } from "react";
import { useAddShard, useSetShardOptions, useSetShardState, useShards, type Shard, type ShardState } from "../../api/knowledge";
import { Segmented } from "../../components/ui";
import { useToasts } from "../../stores";
import { Card, field, ghost, primary } from "./settingsUi";

const STATE_ITEMS = [["resident", "常駐"], ["index_only", "索引のみ"], ["dormant", "休止"]] as const;
const num = (n: number | null | undefined) => (n == null ? "—" : n.toLocaleString("ja-JP"));
const mb = (b: number | undefined) => (b == null ? "—" : b < 1024 * 1024 ? `${Math.max(1, Math.round(b / 1024))} KB` : `${(b / 1024 / 1024).toFixed(1)} MB`);

/** 設定 → 知識の分野。ニュース以外の資料の置き場（分野ごとの DB）を一覧し、状態（常駐・索引のみ・休止）を切り替える。普段は件数と状態だけ。大きさ・開いているか・分野の追加は「詳細（エキスパート）」。
 *  守る資料の分野（金庫）には印を付ける（Noesis の外部 LLM に触れない・本人と連携の鍵 vault だけが読める）。 */
export function KnowledgeCard() {
  const toast = useToasts((s) => s.show);
  const [expert, setExpert] = useState(false);
  const q = useShards(expert);
  const setState = useSetShardState(), add = useAddShard(), setOpt = useSetShardOptions();
  const [newId, setNewId] = useState(""), [newLabel, setNewLabel] = useState(""), [newVault, setNewVault] = useState(false);
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const s = q.data;
  const change = (sh: Shard, state: ShardState) => { if (state !== sh.state) setState.mutate({ id: sh.id, state }, { onError: fail }); };
  return (
    <Card id="knowledge-shards" title="知識の分野" hint="ニュース以外の資料（論文・特許・規格・自分のアイデアなど）を、分野ごとの DB に分けて置きます。常駐は常に開き、索引のみは使うときだけ本文を開き、休止は閉じて読み書きを止めます（中身は残ります）。">
      {!s && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && <p className="text-xs text-red-600" role="alert">分野の一覧を読めませんでした。</p>}
      {s && (
        <ul className="space-y-2" data-testid="shard-list">
          {s.shards.map((sh) => (
            <li key={sh.id} data-testid={`shard-${sh.id}`} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <span className="min-w-0 break-words text-sm font-semibold">{sh.label}</span>
                {sh.vault && <span data-testid={`shard-vault-${sh.id}`} className="rounded-full border border-amber-500/50 bg-amber-500/10 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300">守る資料</span>}
                <span className="num ml-auto text-xs text-zinc-500" data-testid={`shard-count-${sh.id}`}>{sh.state === "dormant" ? "休止中" : `${num(sh.docs)} 件`}</span>
              </div>
              <Segmented value={sh.state} onChange={(v) => change(sh, v)} items={STATE_ITEMS} label={`${sh.label}の状態`} testId={`shard-state-${sh.id}`} className="mt-2" stretch />
              {expert && (
                <p className="num mt-2 break-words text-[11px] leading-relaxed text-zinc-500" data-testid={`shard-detail-${sh.id}`}>
                  {sh.id} ・ 索引 {mb(sh.index_bytes)}（{sh.index_open ? "開" : "閉"}）・ 本体 {mb(sh.body_bytes)}（{sh.body_open ? "開" : "閉"}）・ 本文 {num(sh.body_chars)} 文字 ・ 埋め込み {num(sh.vectors)}
                  {sh.meta_only ? ` ・ 書誌だけ ${sh.meta_only} 件` : ""}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
      <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid="shards-expert" onToggle={(e) => setExpert((e.target as HTMLDetailsElement).open)}>
        <summary className="min-h-11 cursor-pointer content-center text-xs font-medium text-accent-700 dark:text-accent-300">詳細（エキスパート）</summary>
        {s && (
          <div className="mt-2 space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="block text-xs text-zinc-600 dark:text-zinc-300">同時に開く本体の数の上限
                <input type="number" min={1} max={16} aria-label="同時に開く本体の数" data-testid="shard-max-open" value={s.options.max_open_bodies} onChange={(e) => setOpt.mutate({ max_open_bodies: Math.max(1, Math.min(16, Number(e.target.value) || 3)) }, { onError: fail })} className={`${field} mt-1 w-full`} /></label>
              <label className="block text-xs text-zinc-600 dark:text-zinc-300">使われない本体を閉じるまでの秒数
                <input type="number" min={5} max={3600} aria-label="本体を閉じるまでの秒数" data-testid="shard-idle" value={s.options.idle_seconds} onChange={(e) => setOpt.mutate({ idle_seconds: Math.max(5, Math.min(3600, Number(e.target.value) || 120)) }, { onError: fail })} className={`${field} mt-1 w-full`} /></label>
            </div>
            <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); add.mutate({ id: newId.trim(), label: newLabel.trim() || newId.trim(), vault: newVault }, { onSuccess: () => { setNewId(""); setNewLabel(""); setNewVault(false); toast("分野を足しました", "success"); }, onError: fail }); }}>
              <p className="text-xs font-medium text-zinc-600 dark:text-zinc-300">分野を足す</p>
              <div className="grid gap-2 sm:grid-cols-2">
                <input aria-label="分野の名前（英小文字と数字と _）" placeholder="名前（例 biology）" data-testid="shard-new-id" value={newId} onChange={(e) => setNewId(e.target.value)} className={field} />
                <input aria-label="分野の表示名" placeholder="表示名（例 生物）" data-testid="shard-new-label" value={newLabel} onChange={(e) => setNewLabel(e.target.value)} className={field} />
              </div>
              <label className="flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" checked={newVault} onChange={(e) => setNewVault(e.target.checked)} data-testid="shard-new-vault" />守る資料の分野にする（名前が _vault で終わるものは常にそうなります。後から公開には変えられません）</label>
              <button type="submit" className={primary} disabled={add.isPending || !newId.trim()} data-testid="shard-add">足す</button>
            </form>
            <button type="button" className={ghost} onClick={() => q.refetch()}>件数を読み直す</button>
          </div>
        )}
      </details>
    </Card>
  );
}
