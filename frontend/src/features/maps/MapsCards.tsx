import { useState } from "react";
import { useFeatureMap, useRouteMap, type MapRoute, type RouteMapData } from "../../api/maps";
import { ErrorNote, LoadingRows } from "../../components/ui";
import { Card } from "../news/settingsUi";

const chip = "inline-block rounded-md bg-zinc-100 px-1.5 py-0.5 text-[11px] dark:bg-zinc-800";

function Line({ k, v, id }: { k: string; v: React.ReactNode; id?: string }) {
  return <div className="flex flex-wrap justify-between gap-x-4 border-b border-zinc-100 py-1.5 text-xs last:border-0 dark:border-zinc-800" data-testid={id}><dt className="text-zinc-500">{k}</dt><dd className="num min-w-0 break-words text-right font-medium">{v}</dd></div>;
}

/** 「開く」で初めて読み込む（診断の画面を開くだけでは、地図の検査を走らせない）。 */
function Fold({ summary, testid, onOpen, children }: { summary: string; testid: string; onOpen: () => void; children: React.ReactNode }) {
  return (
    <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid={testid} onToggle={(e) => { if ((e.currentTarget as HTMLDetailsElement).open) onOpen(); }}>
      <summary className="min-h-11 cursor-pointer content-center text-xs font-medium text-accent-700 dark:text-accent-300">{summary}</summary>
      <div className="space-y-3 pt-2">{children}</div>
    </details>
  );
}

function RouteRow({ r, labels, guards }: { r: MapRoute; labels: Record<string, string>; guards: Record<string, string> }) {
  return (
    <li className="rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-700" data-testid={`route-${r.id}`}>
      <p className="break-words font-semibold">{r.id}{r.status === "wip" && <span className={`${chip} ml-1.5 bg-amber-500/20 text-amber-900 dark:text-amber-300`}>作成中</span>}<span className={`${chip} ml-1.5`}>{r.channel}</span></p>
      <p className="mt-0.5 break-words text-zinc-500">{labels[r.src] ?? r.src} → {labels[r.dst] ?? r.dst}</p>
      <p className="mt-0.5 break-words">{r.carries}</p>
      <p className="mt-1 flex flex-wrap gap-1">{r.guards.length ? r.guards.map((g) => <span key={g} className={chip} title={guards[g]}>{g}</span>) : <span className={`${chip} bg-red-500/15`}>守りなし</span>}</p>
      {r.notes && <p className="mt-1 break-words text-zinc-500">{r.notes}</p>}
      <p className="mt-1 break-all font-mono text-[11px] text-zinc-400">{r.owner.join(" ・ ")}</p>
    </li>
  );
}

/** 全体が一目で分かる表: 流れの段（行）× 通り道の種類（列）の本数。行を押すと、下の一覧をその段だけにする（もう一度で戻す）。
 *  38 本の一覧を上から読まなくても、「どこからどこへ・何の道が何本あるか」「守りの無い道・作成中がどこにあるか」が先に分かる。 */
function RouteMatrix({ d, stage, onStage }: { d: RouteMapData; stage: string; onStage: (id: string) => void }) {
  const channels = d.channels.filter((c) => d.routes.some((r) => r.channel === c.id));
  const cell = "num px-1.5 py-1 text-right";
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[22rem] text-xs" data-testid="routemap-matrix">
        <caption className="pb-1 text-left text-zinc-500">情報の流れの段ごと・通り道の種類ごとの本数（行を押すと、その段だけを下に出します）</caption>
        <thead><tr><th scope="col" className="px-1.5 py-1 text-left font-medium text-zinc-500">段</th>{channels.map((c) => <th key={c.id} scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500">{c.label}</th>)}<th scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500">計</th><th scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500">作成中</th><th scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500">守りなし</th></tr></thead>
        <tbody>
          {d.stages.map((a) => {
            const rs = d.routes.filter((r) => r.stage === a.id), on = stage === a.id;
            if (rs.length === 0) return null;
            const wip = rs.filter((r) => r.status === "wip").length, bare = rs.filter((r) => r.guards.length === 0).length;
            return (
              <tr key={a.id} className={`border-t border-zinc-100 dark:border-zinc-800 ${on ? "bg-accent-600/10" : ""}`}>
                <th scope="row" className="px-1.5 py-0 text-left font-normal"><button type="button" aria-pressed={on} onClick={() => onStage(on ? "" : a.id)} data-testid={`routemap-stage-${a.id}`} className="min-h-11 text-left font-medium text-accent-700 dark:text-accent-300">{a.label}</button></th>
                {channels.map((c) => { const n = rs.filter((r) => r.channel === c.id).length; return <td key={c.id} className={`${cell} ${n ? "" : "text-zinc-300 dark:text-zinc-600"}`}>{n || "·"}</td>; })}
                <td className={`${cell} font-semibold`}>{rs.length}</td>
                <td className={`${cell} ${wip ? "text-amber-700 dark:text-amber-400" : "text-zinc-300 dark:text-zinc-600"}`}>{wip || "·"}</td>
                <td className={`${cell} ${bare ? "font-semibold text-red-700 dark:text-red-400" : "text-zinc-300 dark:text-zinc-600"}`}>{bare || "·"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function RouteMapCard() {
  const [open, setOpen] = useState(false);
  const [stage, setStage] = useState("");
  const [filter, setFilter] = useState("");
  const q = useRouteMap(open);
  const d = q.data;
  return (
    <Card id="diag-routemap" title="ルートマップ" hint="情報がどの道で流れるかの地図と、関所（外への通信・LLM・外部プロセス・認証）を通らない道が無いかの検査です。外へは通信しません。">
      <Fold summary="開く（ルートの一覧と検査の結果）" testid="routemap-fold" onOpen={() => setOpen(true)}>
        {q.isLoading && <LoadingRows />}
        {q.isError && <ErrorNote onRetry={() => void q.refetch()}>ルートマップを読めませんでした。</ErrorNote>}
        {d && (() => {
          const labels = Object.fromEntries(d.nodes.map((n) => [n.id, n.label]));
          const guards = Object.fromEntries(d.guards.map((g) => [g.id, g.label]));
          const bad = d.verify.failed.length;
          return (
            <>
              <p role="status" data-testid="routemap-verdict" className={`rounded-2xl px-4 py-3 text-xs font-semibold ${bad ? "bg-red-500/10 text-red-800 dark:text-red-300" : "bg-emerald-500/10 text-emerald-800 dark:text-emerald-300"}`}>
                {bad ? `新しい不合格 ${bad} 件` : "関所の検査は合格です"}（検査 {d.verify.total} 件・既知の不合格 {d.verify.known} 件）
              </p>
              <dl>
                <Line k="ルート" v={`${d.routes.length} 本（作成中 ${d.routes.filter((r) => r.status === "wip").length}）`} id="routemap-count" />
                <Line k="守りなしのルート" v={d.unguarded.length ? d.unguarded.join("・") : "なし"} />
              </dl>
              {bad > 0 && <ul className="space-y-1" data-testid="routemap-failed">{d.verify.failed.map((f) => <li key={f.target + f.check} className="rounded-xl border border-red-500/50 bg-red-500/10 px-3 py-1.5 text-xs break-words">{f.check} {f.target}: {f.detail}</li>)}</ul>}
              {d.verify.known_gaps.length > 0 && <ul className="space-y-1" data-testid="routemap-known">{d.verify.known_gaps.map((g) => <li key={g.target + g.check} className="rounded-xl border border-amber-500/50 bg-amber-500/10 px-3 py-1.5 text-xs break-words">既知（危険度 {g.risk}）{g.target}: {g.reason}</li>)}</ul>}
              <div className="overflow-x-auto"><table className="w-full min-w-[18rem] text-xs" data-testid="routemap-kinds"><thead><tr><th className="px-1.5 py-1 text-left font-medium text-zinc-500">検査</th><th className="px-1.5 py-1 text-right font-medium text-zinc-500">合格</th><th className="px-1.5 py-1 text-right font-medium text-zinc-500">既知</th><th className="px-1.5 py-1 text-right font-medium text-zinc-500">不合格</th></tr></thead>
                <tbody>{Object.entries(d.verify.kinds).map(([k, v]) => <tr key={k} className="border-t border-zinc-100 dark:border-zinc-800"><th scope="row" className="px-1.5 py-1 text-left font-normal break-all">{k}</th><td className="num px-1.5 py-1 text-right">{v.ok}</td><td className="num px-1.5 py-1 text-right">{v.known}</td><td className="num px-1.5 py-1 text-right">{v.failed}</td></tr>)}</tbody></table></div>
              <RouteMatrix d={d} stage={stage} onStage={setStage} />
              <input type="search" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="ルートを絞り込む（名前・運ぶ物・守り・ファイル）" aria-label="ルートを絞り込む" className="min-h-11 w-full rounded-xl border border-zinc-200 bg-transparent px-3 text-sm dark:border-zinc-700" data-testid="routemap-filter" />
              {d.stages.filter((a) => !stage || a.id === stage).map((a) => {
                const needle = filter.trim().toLowerCase();
                const rs = d.routes.filter((r) => r.stage === a.id && (!needle || `${r.id} ${r.carries} ${r.notes} ${r.channel} ${r.guards.join(" ")} ${r.owner.join(" ")} ${labels[r.src] ?? r.src} ${labels[r.dst] ?? r.dst}`.toLowerCase().includes(needle)));
                if (rs.length === 0) return null;
                return (
                  <div key={a.id}>
                    <h3 className="mb-1 text-xs font-semibold text-zinc-500">{a.label}（{rs.length}）</h3>
                    <p className="mb-1.5 text-xs text-zinc-500">{a.note}</p>
                    <ul className="space-y-1.5">{rs.map((r) => <RouteRow key={r.id} r={r} labels={labels} guards={guards} />)}</ul>
                  </div>
                );
              })}
            </>
          );
        })()}
      </Fold>
    </Card>
  );
}


export function FeatureMapCard() {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState("");
  const q = useFeatureMap(open);
  const d = q.data;
  const rows = d?.features.filter((f) => !filter || `${f.id} ${f.label} ${f.summary}`.toLowerCase().includes(filter.toLowerCase())) ?? [];
  const bad = d ? d.problems.filter((p) => !p.known) : [];
  return (
    <Card id="diag-featuremap" title="機能マップ" hint="機能ごとの画面・API・ファイル・試験・資料の置き場です。新しい機能を作る前に、同じ仕事をするものが無いかを引きます。">
      <Fold summary="開く（機能の一覧）" testid="featuremap-fold" onOpen={() => setOpen(true)}>
        {q.isLoading && <LoadingRows />}
        {q.isError && <ErrorNote onRetry={() => void q.refetch()}>機能マップを読めませんでした。</ErrorNote>}
        {d && (
          <>
            <p role="status" data-testid="featuremap-verdict" className={`rounded-2xl px-4 py-3 text-xs font-semibold ${bad.length ? "bg-red-500/10 text-red-800 dark:text-red-300" : "bg-emerald-500/10 text-emerald-800 dark:text-emerald-300"}`}>
              機能 {d.stats.features} 件・画面 {d.stats.screens} 本・API {d.stats.api} 本・ファイル {d.stats.files} 件{bad.length ? `・ずれ ${bad.length} 件` : "・どれも属す先があります"}
            </p>
            {bad.length > 0 && <ul className="space-y-1" data-testid="featuremap-problems">{bad.map((p) => <li key={p.target + p.check} className="rounded-xl border border-red-500/50 bg-red-500/10 px-3 py-1.5 text-xs break-words">{p.check} {p.target}: {p.detail}</li>)}</ul>}
            <input type="search" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="機能を絞り込む" aria-label="機能を絞り込む" className="min-h-11 w-full rounded-xl border border-zinc-200 bg-transparent px-3 text-sm dark:border-zinc-700" data-testid="featuremap-filter" />
            <ul className="space-y-1.5" data-testid="featuremap-list">
              {rows.map((f) => (
                <li key={f.id} className="rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-700" data-testid={`feature-${f.id}`}>
                  <p className="break-words font-semibold">{f.label}<span className={`${chip} ml-1.5`}>{f.id}</span></p>
                  <p className="mt-0.5 break-words text-zinc-500">{f.summary}</p>
                  <p className="num mt-1 text-zinc-500">画面 {f.screens.length}・API {f.api.length}・ファイル {f.files.length}・試験 {f.tests.length}・E2E {f.e2e.length}・資料 {f.docs.length}・ルート {f.routes.length}</p>
                  {f.screens.length > 0 && <p className="mt-0.5 break-all font-mono text-[11px] text-zinc-400">{f.screens.map((s) => s.path).join(" ・ ")}</p>}
                </li>
              ))}
            </ul>
          </>
        )}
      </Fold>
    </Card>
  );
}
