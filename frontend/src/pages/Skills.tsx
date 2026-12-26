import { useState } from "react";
import { useSkills, type SkillFlag, type SkillRow } from "../api/skills";
import { ErrorNote, List, ListRow, PageHeader } from "../components/ui";

const FLAG: Record<SkillFlag["kind"], string> = { often_fails: "よく失敗する", stumble_linked: "同じつまずきに結び付く", polish_candidate: "磨き込みの候補", review_only: "見直し（変えない）" };
const ORIGIN = { download: "ダウンロード（変えない）", own: "自作（磨き込み可）" } as const;

function rate(s: SkillRow) {
  const r = s.stats.failure_rate;
  return s.stats.uses === 0 ? "未使用" : r == null ? `${s.stats.uses} 回（結果待ち）` : `${s.stats.uses} 回・失敗 ${Math.round(r * 100)}%`;
}

/** スキルの台帳の一覧（段 3）。ナビには出さず /skills を直接開く。正本は Noesis の台帳。ここは読むだけ（承認は日々要らない・戻す操作は AONEXIS 側）。 */
export default function SkillsPage() {
  const q = useSkills();
  const [open, setOpen] = useState("");
  if (q.isError) return <div className="mx-auto max-w-3xl p-4"><ErrorNote onRetry={() => void q.refetch()}>スキルの台帳を読めません。</ErrorNote></div>;
  const data = q.data;
  return (
    <div className="nh-ledger nh-skills mx-auto max-w-3xl space-y-5 p-4 md:p-7" data-testid="skills-page">
      <PageHeader title="スキルの台帳" lead={data ? `${data.skills.length} 件・印のあるもの ${data.flagged} 件（直近 ${data.window_days} 日の使用から）` : "読み込み中…"} />
      {data && data.skills.length > 0 && (
        <dl className="nh-statstrip nh-pc-only" aria-hidden>
          <div><dt>台帳のスキル</dt><dd className="num">{data.skills.length}</dd></div>
          <div><dt>印のあるもの</dt><dd className="num">{data.flagged}</dd></div>
          <div><dt>よく失敗する</dt><dd className="num">{data.skills.filter((s) => s.flags.some((f) => f.kind === "often_fails")).length}</dd></div>
          <div><dt>無効</dt><dd className="num">{data.skills.filter((s) => !s.enabled).length}</dd></div>
        </dl>
      )}
      {data && !data.migrated && data.skills.length === 0 && <p className="text-sm text-zinc-500" data-testid="skills-empty">まだ台帳に写していません（AONEXIS からの移行が済むと並びます）。</p>}
      {data && data.skills.length > 0 && (
        <List testId="skills-list">
          {data.skills.map((s) => (
            <div key={s.id}>
              <ListRow title={s.name} testId={`skill-${s.id}`} tone={s.flags.some((f) => f.kind === "often_fails") ? "alert" : s.flags.length ? "caution" : undefined}
                hint={`${ORIGIN[s.origin]}${s.version ? ` ・ ${s.version}` : ""}${s.enabled ? "" : " ・ 無効"}${s.flags.length ? ` ・ ${s.flags.map((f) => FLAG[f.kind]).join("、")}` : ""}`}
                value={rate(s)} onClick={() => setOpen(open === s.id ? "" : s.id)} chevron={false} />
              {open === s.id && (
                <div className="space-y-2 border-t border-zinc-100 px-4 py-3 text-xs text-zinc-600 dark:border-zinc-800 dark:text-zinc-400" data-testid={`skill-detail-${s.id}`}>
                  {s.summary && <p>{s.summary}</p>}
                  <p>検査: {s.verdict || "—"} ・ 許可: {(s.grants.scope ?? []).join("・") || "—"}{s.grants.scripts ? "・台本あり" : ""} ・ 承認: {s.approved_by || "—"}</p>
                  {s.flags.map((f) => <p key={f.kind} className="font-semibold">{FLAG[f.kind]}: <span className="font-normal">{f.why}</span></p>)}
                  {Object.keys(s.stats.stumbles).length > 0 && <p>結び付いたつまずき: {Object.entries(s.stats.stumbles).map(([fp, n]) => `${fp}（${n} 回）`).join("、")}</p>}
                  <ul className="space-y-0.5">{s.versions.map((v) => <li key={v.version}>版 {v.version}（{v.tree_sha256}）{v.verdict && ` ・ ${v.verdict}`}{v.rewrites ? ` ・ 磨き込み ${v.rewrites} 回` : ""}{s.by_version[v.version] ? ` ・ ${s.by_version[v.version].uses} 回使用・失敗 ${s.by_version[v.version].failure}` : ""}</li>)}</ul>
                </div>
              )}
            </div>
          ))}
        </List>
      )}
    </div>
  );
}
