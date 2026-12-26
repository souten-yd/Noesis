import { useState } from "react";
import { usePitfalls, type Pitfall, type PitfallSort } from "../api/pitfalls";
import { EmptyState, ErrorNote, LoadingRows, PageHeader } from "../components/ui";
import { Card } from "../features/news/settingsUi";

const SORTS: { id: PitfallSort; label: string }[] = [{ id: "repeats", label: "再発の多い順" }, { id: "recent", label: "新しい順" }, { id: "count", label: "回数の多い順" }];
const STATUS: { id: string; label: string }[] = [{ id: "", label: "すべて" }, { id: "open", label: "未解決" }, { id: "reopened", label: "直したのに再発" }, { id: "resolved", label: "解決済み" }];
const SOURCE_LABEL: Record<string, string> = { gate: "関門", test: "試験", user_correction: "利用者の訂正", post_merge_fix: "マージ後の直し", agent: "担い手" };
const clock = (iso: string) => (iso ? new Date(iso).toLocaleDateString("ja-JP", { month: "numeric", day: "numeric" }) : "—");
const BADGE: Record<Pitfall["status"], string> = {
  open: "bg-amber-500/15 text-amber-900 dark:text-amber-300", reopened: "bg-red-500/15 text-red-800 dark:text-red-300", resolved: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
};
const BADGE_TEXT: Record<Pitfall["status"], string> = { open: "未解決", reopened: "直したのに再発", resolved: "解決済み" };

function Item({ p }: { p: Pitfall }) {
  return (
    <li className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900" data-testid="pitfall-item">
      <div className="flex flex-wrap items-center gap-2">
        <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${BADGE[p.status]}`}>{BADGE_TEXT[p.status]}</span>
        <span className="num text-xs font-semibold" data-testid="pitfall-repeats">再発 {p.repeats} 回</span>
        <span className="text-xs text-zinc-500">出現 {p.count} 件・{clock(p.first_at)}〜{clock(p.last_at)}</span>
      </div>
      <p className="mt-2 break-words text-sm font-medium leading-snug">{p.symptom}</p>
      {p.files.length > 0 && <p className="mt-1 break-all text-[11px] text-zinc-500">{p.files.join(" ・ ")}</p>}
      <div className="mt-2 rounded-xl bg-zinc-50 px-3 py-2 text-xs leading-relaxed dark:bg-zinc-800/60" data-testid="pitfall-fix">
        {p.fix ? <>
          <p className="font-semibold">効いた直し{p.fix.pr && <span className="num"> PR {p.fix.pr}</span>}{p.fix.commit && <span className="num"> ・ {p.fix.commit.slice(0, 8)}</span>}</p>
          {p.fix.how && <p className="mt-0.5 break-words">{p.fix.how}</p>}
          {p.fix.cause && <p className="mt-0.5 break-words text-zinc-500">原因: {p.fix.cause}</p>}
          {p.after_fix > 0 && <p className="mt-0.5 font-semibold text-red-700 dark:text-red-300">直した後に {p.after_fix} 回、また出ました</p>}
        </> : <p className="text-zinc-500">直し方はまだ記録がありません</p>}
      </div>
      {p.sources && <p className="mt-2 text-[11px] text-zinc-500">{Object.entries(p.sources).map(([k, v]) => `${SOURCE_LABEL[k] ?? k} ${v}`).join("・")}</p>}
    </li>
  );
}

/** つまずきの台帳（掲示板の段 2）。同じ指紋のつまずきを束ね、再発の多い順に直し方つきで見せる。 */
export default function PitfallsPage() {
  const [sort, setSort] = useState<PitfallSort>("repeats");
  const [status, setStatus] = useState("");
  const q = usePitfalls(sort, status);
  const t = q.data?.totals;
  return (
    <div className="nh-ledger space-y-4" data-testid="pitfalls-page">
      <PageHeader title="つまずき" lead="AI が失敗した出来事（関門・試験・訂正・マージ後の直し）を、同じ原因ごとに束ねています。再発の多いものから、効いた直しを見られます。" />
      {t && (
        <dl className="nh-statstrip grid grid-cols-2 gap-2 sm:grid-cols-4" data-testid="pitfall-totals">
          {[["束ねた件数", t.pitfalls], ["未解決", t.unresolved], ["再発の合計", t.repeats], ["直したのに再発", t.after_fix]].map(([k, v]) => (
            <div key={String(k)} className="rounded-2xl border border-zinc-200 px-3 py-2 dark:border-zinc-800"><dt className="text-[11px] text-zinc-500">{k}</dt><dd className="num text-lg font-bold">{v}</dd></div>
          ))}
        </dl>
      )}
      <div className="flex flex-wrap gap-2" role="group" aria-label="並べ替えと絞り込み">
        {SORTS.map((s) => <button key={s.id} type="button" aria-pressed={sort === s.id} onClick={() => setSort(s.id)} className={`min-h-11 rounded-lg border px-3 text-xs font-medium ${sort === s.id ? "border-accent-600 bg-accent-600/10 text-accent-700 dark:text-accent-300" : "border-zinc-300 dark:border-zinc-700"}`}>{s.label}</button>)}
        <select aria-label="状態" value={status} onChange={(e) => setStatus(e.target.value)} className="h-11 rounded-lg border border-zinc-300 bg-white px-3 text-xs dark:border-zinc-700 dark:bg-zinc-900">
          {STATUS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
        </select>
      </div>
      {q.isLoading && <LoadingRows />}
      {q.isError && <ErrorNote onRetry={() => q.refetch()}>つまずきの一覧を読めませんでした</ErrorNote>}
      {q.data && q.data.items.length === 0 && <EmptyState testId="pitfalls-empty" title="まだ記録がありません" hint="開発側（AONEXIS）が関門の不合格などを送ると、ここに束ねて出ます。" />}
      {q.data && q.data.items.length > 0 && <Card id="pitfall-list" title="つまずきの一覧"><ul className="nh-tiles space-y-2" style={{ ["--tile" as string]: "460px" }}>{q.data.items.map((p) => <Item key={p.fingerprint} p={p} />)}</ul></Card>}
    </div>
  );
}
