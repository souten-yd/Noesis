import { Link } from "react-router-dom";
import { useHotTopics } from "../../api/analytics";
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
export function HotBoard({ limit = 6 }: { limit?: number }) {
  const h = useHotTopics({ kind: "", lang: "" });
  if (h.isLoading || h.isError || !h.data) return null;
  const top = h.data.top.slice(0, limit);
  return (
    <section className="lx-section" data-testid="hot-mini" aria-labelledby="wk-hot">
      <div className="lx-section-h"><h2 id="wk-hot">急に増えた語</h2><Link to="/analytics#sec-hot" className="lx-section-x lx-more">話題の動き<span aria-hidden>›</span></Link></div>
      {top.length === 0 ? <p className="text-[13px] text-zinc-500">{h.data.enough_history ? "いまは目立って増えた語はありません" : "履歴をためています（3 日分で点数が出ます）"}</p> : (
        <ol className="nh-hot">
          {top.map((t, i) => (
            <li key={t.term}>
              <Link to="/analytics#sec-hot" data-testid="hot-mini-item" title={`点数 ${t.score?.toFixed(1) ?? "—"} · ${t.count} 件 · 出どころ ${t.sources}`}>
                <span className="n num" aria-hidden>{i + 1}</span>
                <span className="t">{t.label}{t.kind === "entity" ? "（物）" : ""}</span>
                <Sparkline values={t.spark} max={Math.max(1, ...t.spark.map((v) => v ?? 0))} heightClass="h-5" className="s" />
                <span className="g num">{t.growth_pct != null ? `+${Math.round(t.growth_pct)}%` : `${t.count} 件`}</span>
              </Link>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
