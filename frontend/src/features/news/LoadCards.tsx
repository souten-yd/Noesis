import { useOwnLoad, usePeer, usePeerLoad, type LoadPoint, type LoadSummary } from "../../api/peer";
import { useQnap, useQnapLoad } from "../../api/qnap";
import { Card, ghost } from "./settingsUi";

const bytes = (n: number) => (n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(1)} GB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : n >= 1 << 10 ? `${Math.round(n / (1 << 10))} KB` : `${n} B`);
const num = (n: number) => n.toLocaleString("ja-JP");
const hm = (t: number) => new Date(t * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });

/** 24 時間の折れ線（点は最大 144。色は currentColor。CPU は最大も薄く）。値は title で読める。 */
function Line({ pts, pick, label, fmt, id }: { pts: LoadPoint[]; pick: (p: LoadPoint) => number; label: string; fmt: (v: number) => string; id: string }) {
  if (pts.length < 2) return <p className="text-[11px] text-zinc-500" data-testid={`${id}-empty`}>{label}: 点がまだ足りません。</p>;
  const vals = pts.map(pick), max = Math.max(1e-9, ...vals);
  const W = 300, H = 40, step = W / (pts.length - 1);
  const d = vals.map((v, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)},${(H - 2 - (v / max) * (H - 4)).toFixed(1)}`).join(" ");
  return (
    <div>
      <p className="num flex justify-between text-[11px] text-zinc-500"><span>{label}</span><span>最大 {fmt(max)}</span></p>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${label}の 24 時間の推移（最大 ${fmt(max)}）`} className="h-14 w-full text-accent-600" data-testid={id}>
        <path d={d} fill="none" stroke="currentColor" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        <line x1="0" x2={W} y1={H - 0.5} y2={H - 0.5} stroke="currentColor" strokeOpacity="0.25" vectorEffect="non-scaling-stroke" />
        <title>{`${hm(pts[0].t)} から ${hm(pts[pts.length - 1].t)}`}</title>
      </svg>
    </div>
  );
}

function LoadView({ s, prefix }: { s: LoadSummary; prefix: string }) {
  const today = s.daily[s.daily.length - 1];
  return (
    <>
      {today ? (
        <p className="num text-xs font-medium" data-testid={`${prefix}-line`}>
          今日: CPU 平均 {today.cpu_avg}%・最大 {today.cpu_max}%（機械全体 最大 {today.mach_max}%）· メモリ 最大 {bytes(today.rss_max)}（空き 最小 {bytes(today.avail_min)}）· ディスク書き込み {bytes(today.disk_wb)}・読み込み {bytes(today.disk_rb)} · SQL {num(today.sql_n)} 回
        </p>
      ) : <p className="text-xs text-zinc-500" data-testid={`${prefix}-none`}>まだ記録がありません（1 分ごとに 1 点、まとめ書きの間隔で残ります）。</p>}
      <Line pts={s.series} pick={(p) => p.cpu_proc} label="CPU（プロセス・1 コア=100%）" fmt={(v) => `${v.toFixed(1)}%`} id={`${prefix}-cpu`} />
      <Line pts={s.series} pick={(p) => p.rss} label="常駐メモリ（RSS）" fmt={bytes} id={`${prefix}-rss`} />
      <Line pts={s.series} pick={(p) => p.disk_wb} label="ディスクの書き込み（機械全体・1 区間）" fmt={bytes} id={`${prefix}-wr`} />
      {s.slow.length > 0 && (
        <div data-testid={`${prefix}-slow-top`} className="text-xs"><p className="font-medium text-zinc-500">遅い問い合わせ（24 時間・合計時間の上位 3）</p>
          <ul className="num mt-1 space-y-0.5">{s.slow.slice(0, 3).map((q) => <li key={q.sql} className="break-all"><span className="font-mono text-[11px]">{q.sql}</span> <span className="text-zinc-500">{num(q.n)} 回・合計 {q.ms} ms・最大 {q.max_ms} ms</span></li>)}</ul></div>
      )}
      <details className="rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700" data-testid={`${prefix}-expert`}>
        <summary className="min-h-11 cursor-pointer content-center text-xs font-medium text-accent-700 dark:text-accent-300">詳細（エキスパート）</summary>
        <div className="space-y-3 pt-2">
          <div className="overflow-x-auto"><table className="w-full min-w-[32rem] text-xs" data-testid={`${prefix}-daily`}><caption className="pb-1 text-left text-zinc-500">日ごと（最大・平均・合計）</caption>
            <thead><tr>{["日", "CPU 平均/最大", "RSS 最大", "空き 最小", "書き込み", "読み込み", "SQL 回数/ms", "待ち 最大"].map((h) => <th key={h} scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500 first:text-left">{h}</th>)}</tr></thead>
            <tbody>{[...s.daily].reverse().map((d) => <tr key={d.day} className="border-t border-zinc-100 dark:border-zinc-800"><th scope="row" className="num whitespace-nowrap px-1.5 py-1 text-left font-normal">{d.day.slice(5)}</th>
              <td className="num px-1.5 py-1 text-right">{d.cpu_avg}/{d.cpu_max}%</td><td className="num px-1.5 py-1 text-right">{bytes(d.rss_max)}</td><td className="num px-1.5 py-1 text-right">{bytes(d.avail_min)}</td>
              <td className="num px-1.5 py-1 text-right">{bytes(d.disk_wb)}（{num(d.disk_wio)} 回）</td><td className="num px-1.5 py-1 text-right">{bytes(d.disk_rb)}（{num(d.disk_rio)} 回）</td><td className="num px-1.5 py-1 text-right">{num(d.sql_n)}/{num(Math.round(d.sql_ms))}</td><td className="num px-1.5 py-1 text-right">{d.queue_max}</td></tr>)}</tbody></table></div>
          {s.io && s.io.hours.length > 0 && <div className="overflow-x-auto"><table className="w-full min-w-[32rem] text-xs" data-testid={`${prefix}-io`}><caption className="pb-1 text-left text-zinc-500">1 時間あたりの書き込み・読み込み（平均 書き込み {bytes(s.io.avg_per_hour.process.write_bytes)}・{num(s.io.avg_per_hour.process.write_calls)} 回／時間。まとめ書き {s.io.avg_per_hour.flushes} 回／時間）</caption>
            <thead><tr>{["時間", "書き込み（プロセス）", "書き込み（ディスク）", "読み込み（プロセス）", "まとめ書き"].map((h) => <th key={h} scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500 first:text-left">{h}</th>)}</tr></thead>
            <tbody>{[...s.io.hours].reverse().slice(0, 24).map((h) => <tr key={h.hour} className="border-t border-zinc-100 dark:border-zinc-800"><th scope="row" className="num whitespace-nowrap px-1.5 py-1 text-left font-normal">{hm(h.hour)}</th>
              <td className="num px-1.5 py-1 text-right">{bytes(h.process.write_bytes)}（{num(h.process.write_calls)} 回）</td><td className="num px-1.5 py-1 text-right">{bytes(h.disk.write_bytes)}（{num(h.disk.write_ops)} 回）</td>
              <td className="num px-1.5 py-1 text-right">{bytes(h.process.read_bytes)}（{num(h.process.read_calls)} 回）</td><td className="num px-1.5 py-1 text-right">{h.flushes} 回</td></tr>)}</tbody></table></div>}
          {s.ops.length > 0 && <div className="overflow-x-auto"><table className="w-full min-w-[20rem] text-xs" data-testid={`${prefix}-ops`}><caption className="pb-1 text-left text-zinc-500">処理ごとの回数と時間（24 時間）</caption>
            <thead><tr>{["処理", "回数", "合計 ms", "最大 ms"].map((h) => <th key={h} scope="col" className="px-1.5 py-1 text-right font-medium text-zinc-500 first:text-left">{h}</th>)}</tr></thead>
            <tbody>{s.ops.map((o) => <tr key={o.name} className="border-t border-zinc-100 dark:border-zinc-800"><th scope="row" className="px-1.5 py-1 text-left font-normal">{o.name}</th><td className="num px-1.5 py-1 text-right">{num(o.n)}</td><td className="num px-1.5 py-1 text-right">{num(Math.round(o.ms))}</td><td className="num px-1.5 py-1 text-right">{num(Math.round(o.max_ms))}</td></tr>)}</tbody></table></div>}
          {s.slow.length > 3 && <ul className="num space-y-0.5 text-xs" data-testid={`${prefix}-slow`}>{s.slow.slice(3).map((q) => <li key={q.sql} className="break-all"><span className="font-mono text-[11px]">{q.sql}</span> <span className="text-zinc-500">{num(q.n)} 回・{q.ms} ms</span></li>)}</ul>}
          {Object.keys(s.funnel).length > 0 && <p className="num text-xs text-zinc-500" data-testid={`${prefix}-funnel`}>取得の件数（24 時間）: {Object.entries(s.funnel).map(([k, v]) => `${k} ${num(v)}`).join(" · ")}</p>}
          <p className="num text-xs text-zinc-500" data-testid={`${prefix}-cost`}>計測の重さ: 1 点 {s.cost.self_ms_avg} ms の CPU・SQL フック {s.cost.hook_ms_per_min} ms/分（常駐の CPU の約 {s.cost.cpu_share_pct}%）· 記録 {num(s.info.samples)} 点・{bytes(s.info.file_bytes)}</p>
        </div>
      </details>
    </>
  );
}

/** 診断 → 相手（primary）の負荷。つないでいるときだけ。写した記録（30 日）の要約と、改善の材料の書き出し。 */
export function PeerLoadCard() {
  const p = usePeer();
  const on = !!p.data?.paired;
  const q = usePeerLoad(on);
  if (!on) return null;
  return (
    <Card id="diag-peer-load" title="相手の負荷（QNAP の記録）" hint="相手の Noesis が 1 分ごとに測った CPU・メモリ・読み書き・SQL・処理の時間を、同期で写したものです。改善の材料として JSON で書き出せます。">
      {!q.data && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && <p className="text-xs text-red-600" role="alert">相手の負荷を読めませんでした。</p>}
      {q.data && <LoadView s={q.data} prefix="peer-load" />}
      <a href="/api/v1/peer/load/export" download className={`${ghost} inline-flex items-center`} data-testid="peer-load-export">相手の負荷を JSON で書き出す</a>
    </Card>
  );
}

/** 診断 → この Noesis の負荷の記録（primary で常に測る）。 */
export function OwnLoadCard() {
  const q = useOwnLoad(true);
  return (
    <Card id="diag-own-load" title="この Noesis の負荷の記録" hint="1 分ごとに測り、まとめ書き（設定の保存の間隔）で残します（既定 30 日・上限あり）。追う側の Noesis がこれを写します。">
      {!q.data && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && <p className="text-xs text-red-600" role="alert">負荷の記録を読めませんでした。</p>}
      {q.data && <LoadView s={q.data} prefix="own-load" />}
      <a href="/api/v1/load/export" download className={`${ghost} inline-flex items-center`} data-testid="own-load-export">負荷の記録を JSON で書き出す</a>
    </Card>
  );
}

/** 診断 → QNAP の機械（QnapAssistant）の負荷。つないでいるときだけ。1 分ごとの記録を同期で写したものの要約（普段）と、詳細・JSON の書き出し（エキスパート）。 */
export function QnapLoadCard() {
  const p = useQnap();
  const on = !!p.data?.paired;
  const q = useQnapLoad(on);
  if (!on) return null;
  return (
    <Card id="diag-qnap-load" title="QNAP の機械の負荷（QnapAssistant）" hint="QNAP の QnapAssistant が 1 分ごとに測った CPU・メモリ・ディスクの読み書き・待ち（LLM の状態は JSON に含まれます）を、同期で写したものです。QNAP の書き込みを増やさないよう、QNAP ではまとめて書いています。">
      {!q.data && !q.isError && <p className="text-xs text-zinc-500" role="status">読み込み中…</p>}
      {q.isError && <p className="text-xs text-red-600" role="alert">QNAP の負荷を読めませんでした。</p>}
      {q.data && <LoadView s={q.data} prefix="qnap-load" />}
      <a href="/api/v1/qnap/load/export" download className={`${ghost} inline-flex items-center`} data-testid="qnap-load-export">QNAP の負荷を JSON で書き出す</a>
    </Card>
  );
}
