/** 「今週」の一番上の「要点」（docs/design-pc-layout.md 3.1。利用者 2026-12-04「まとめをいい感じにして」「カードに入っていれば別の欄は不要かも」）。
 *  3 段で読む深さを選ぶ: ①ここ＝全体の 3 行（10 秒で読む）②下の「分野ごとの今週」＝分野の流れとトップニュース ③「全文を読む」＝チャンネルごとの傾向・注目点と出典。
 *  以前の 2 つのバブル（開かないと 2 行で切れる）は、新しい「今週」では出さない（古い 5 デザインは DigestCards のまま）。
 *  AI が書いたまとめと、AI なしの見出しの一覧は、印と形（番号つきの 3 行／記事の題のリンクの並び）で見分けられる。 */
import { useState } from "react";
import { Sheet } from "../../components/ui";
import { useDigests, type Digest } from "../../api/news";
import { useExpertOn } from "../ui/useUiPrefs";
import { DigestBody, dayLabel, withCitations, type DigestLinks } from "./DigestCards";
import { digestKeyLines } from "./digestText";

type Period = "daily" | "weekly";
const PERIODS: [Period, string][] = [["daily", "今朝"], ["weekly", "今週"]];
const external = (url: string) => /^https?:\/\//.test(url);

/** 見出しの一覧（AI なし）の 1 行「題（出どころ） [n]」を、題そのものを元の記事へのリンクにして出す。 */
function HeadlineRow({ line, digest }: { line: string; digest: Digest }) {
  const m = /\[(\d{1,3})\]\s*$/.exec(line);
  const src = m ? digest.sources?.find((s) => s.n === Number(m[1])) : undefined;
  const text = line.replace(/\s*\[\d{1,3}\]\s*$/, "");
  return <li>{src?.url ? <a href={src.url} {...(external(src.url) ? { target: "_blank", rel: "noopener noreferrer" } : {})}>{text}</a> : text}</li>;
}

export function DigestBrief({ onTopic, channels = [], onChannel }: { onTopic: (topic: string) => void; channels?: { id: string; name: string }[]; onChannel?: (id: string) => void }) {
  const { data, isError } = useDigests();
  const expert = useExpertOn();
  const [period, setPeriod] = useState<Period>("daily");
  const [full, setFull] = useState(false);
  if (isError || !data) return null;
  const digest = data.latest[period];
  const failed = !!digest && !digest.body;
  const lines = digest && !failed ? digestKeyLines(digest.body) : [];
  const links: DigestLinks = {
    topics: [...new Set((digest?.sources ?? []).flatMap((s) => s.topics ?? []))],
    onTopic: (t) => { setFull(false); onTopic(t); },
    channelOf: (heading) => channels.find((c) => c.name === heading)?.id ?? null,
    onChannel: onChannel && ((id) => { setFull(false); onChannel(id); }),
  };
  return (
    <section className="wk-brief" aria-labelledby="wk-brief-title" data-testid="digests" data-period={period} data-kind={!digest ? "none" : failed ? "failed" : digest.fallback ? "headlines" : "ai"}>
      <div className="wk-brief-head">
        <h2 id="wk-brief-title">要点</h2>
        <div className="wk-brief-seg" role="radiogroup" aria-label="まとめの期間">
          {PERIODS.map(([id, label]) => (
            <button key={id} type="button" role="radio" aria-checked={period === id} data-testid={`brief-${id}`} onClick={() => setPeriod(id)}>{label}</button>
          ))}
        </div>
        {digest && <span className="nw-muted wk-brief-day">{dayLabel(digest)}</span>}
        {digest && !failed && (digest.fallback
          ? <span className="wk-mark" data-kind="plain" data-testid="digest-fallback" title={digest.error || "AI が使えなかったので、記事の題を並べています"}>見出しの一覧（AI なし）</span>
          : <span className="wk-mark" data-kind="ai" data-testid="digest-ai" title={expert && digest.model ? digest.model.replace(/^cloud:/, "") : "AI が記事から書きました。間違いを含むことがあります"}>AI のまとめ</span>)}
      </div>
      {!digest ? <p className="nw-muted wk-brief-none">{period === "daily" ? "今朝のまとめ" : "今週のまとめ"}は、まだ作られていません。</p>
        : failed ? <p role="alert" className="nw-note" style={{ margin: 0 }} data-testid="digest-failed">まとめを作れませんでした。{digest.error}</p>
        : digest.fallback ? <ul className="wk-brief-heads" data-testid="brief-headlines">{lines.map((l, i) => <HeadlineRow key={i} line={l} digest={digest} />)}</ul>
        : <ol className="wk-brief-lines" data-testid="brief-lines">{lines.map((l, i) => <li key={i}><span className="wk-brief-n num" aria-hidden>{i + 1}</span><p>{withCitations(l, digest.sources)}</p></li>)}</ol>}
      {digest && !failed && <p className="wk-brief-foot"><button type="button" className="wk-link" data-testid="brief-full" onClick={() => setFull(true)}>{digest.fallback ? "一覧をすべて見る" : "チャンネルごとの詳細と出典を読む"}<span aria-hidden> ›</span></button></p>}
      {digest && !failed && (
        <Sheet open={full} onClose={() => setFull(false)} title={`${digest.label}（${dayLabel(digest)}）`} testId="brief-sheet">
          <div className="nw wk-brief-full" data-design="week">
            <p className="nw-muted" style={{ margin: "0 0 8px", fontSize: ".78rem" }}>{digest.fallback ? "AI が使えなかったので、記事の題を並べています。" : "チャンネル（設定の検索テーマ）ごとの傾向・主な技術・注目点です。[番号] を押すと元の記事が開きます。"}</p>
            <DigestBody digest={digest} links={links} />
          </div>
        </Sheet>
      )}
    </section>
  );
}
