import { useState } from "react";
import { Link } from "react-router-dom";
import { useHotTopics, type HotTopic } from "../../api/analytics";
import { Sparkline } from "../../components/ui";

/** ニュースのホームに出す、急に増えた語（ホットトピック）の上位 5（押すと分析へ）。履歴が足りない・無いときは 1 行だけ。 */
export function HotMini() {
  const h = useHotTopics({ kind: "", lang: "" });
  if (h.isLoading || h.isError || !h.data) return null;
  const top = h.data.top.slice(0, 5);
  return (
    <div className="nw-note nw-hot" data-testid="hot-mini" style={{ marginBottom: 8 }}>
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
        <Link to="/analytics#sec-hot" className="nw-kicker" style={{ minHeight: 44, display: "inline-flex", alignItems: "center" }}>急に増えた語</Link>
        {top.length === 0 ? <span className="nw-muted" style={{ fontSize: ".75rem" }}>{h.data.enough_history ? "いまは目立って増えた語はありません" : "履歴をためています（3 日分で点数が出ます）"}</span>
          : top.map((t, i) => (
            <Link key={t.term} to="/analytics#sec-hot" data-testid="hot-mini-item" className="nw-btn" style={{ minHeight: 44, fontSize: ".75rem" }} title={`点数 ${t.score?.toFixed(1)} · ${t.count} 件`}>{i + 1}. {t.label}{t.kind === "entity" ? "（物）" : ""}</Link>
          ))}
      </div>
    </div>
  );
}

/** PC の「今週」の「急に増えた語」: 順位・語・この 8 日の線・増え方。HotMini と同じ問い合わせ（1 回）を使う。押すと話題の動きへ。 */
/** 線に触れると、その日の数を右の欄に出す（PC のポインタだけ。触れていないときは増え方）。動くのは細い印 1 本だけ。 */
function HotRow({ t, i, days }: { t: HotTopic; i: number; days: string[] }) {
  const [at, setAt] = useState<number | null>(null);
  const n = t.spark.length;
  const move = (e: React.MouseEvent<HTMLSpanElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    if (n > 0 && r.width > 0) setAt(Math.max(0, Math.min(n - 1, Math.round(((e.clientX - r.left) / r.width) * (n - 1)))));
  };
  const day = at != null && days[at] ? days[at].slice(5).replace("-", "/") : "";
  return (
    <li>
      <Link to="/analytics#sec-hot" data-testid="hot-mini-item" title={at == null ? `点数 ${t.score?.toFixed(1) ?? "—"} · ${t.count} 件 · 出どころ ${t.sources}` : undefined}>
        <span className="n num" aria-hidden>{i + 1}</span>
        <span className="t">{t.label}{t.kind === "entity" ? "（物）" : ""}</span>
        <span className="sw" onMouseMove={move} onMouseLeave={() => setAt(null)}>
          <Sparkline values={t.spark} max={Math.max(1, ...t.spark.map((v) => v ?? 0))} heightClass="h-5" className="s" />
          {at != null && n > 1 && <i aria-hidden style={{ left: `${(at / (n - 1)) * 100}%` }} />}
        </span>
        <span className="g num" data-at={at != null || undefined}>{at != null ? `${day} ${t.spark[at] ?? 0} 件` : t.growth_pct != null ? `+${Math.round(t.growth_pct)}%` : `${t.count} 件`}</span>
      </Link>
    </li>
  );
}

export function HotBoard({ limit = 6 }: { limit?: number }) {
  const h = useHotTopics({ kind: "", lang: "" });
  if (h.isLoading || h.isError || !h.data) return null;
  const top = h.data.top.slice(0, limit);
  return (
    <section className="lx-section" data-testid="hot-mini" aria-labelledby="wk-hot">
      <div className="lx-section-h"><h2 id="wk-hot">急に増えた語</h2><Link to="/analytics#sec-hot" className="lx-section-x lx-more">話題の動き<span aria-hidden>›</span></Link></div>
      {top.length === 0 ? <p className="text-[13px] text-zinc-500">{h.data.enough_history ? "いまは目立って増えた語はありません" : "履歴をためています（3 日分で点数が出ます）"}</p> : (
        <ol className="nh-hot">
          {top.map((t, i) => <HotRow key={t.term} t={t} i={i} days={h.data.spark_days ?? []} />)}
        </ol>
      )}
    </section>
  );
}
