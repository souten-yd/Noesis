/** 機械翻訳・LLM の訳の印。開くと原文（題・抜粋）が見られる。機械翻訳には本文の訳（あれば）と「本文を訳す」ボタン（無ければ要求）も出す。 */
import { useEffect, useState } from "react";
import type { NewsItem } from "../../api/news";
import { WAIT_GIVE_UP_MS, WAIT_POLL_MS, useArticleTranslation, useRequestTranslation } from "../../api/translate";
import { useToasts } from "../../stores";
import { useExpertOn } from "../ui/useUiPrefs";

/** 画面に出す題。機械翻訳の題があればそれ（原文は印を開くと見られる）。 */
export function shownTitle(item: Pick<NewsItem, "title" | "mt">): string {
  return item.mt?.title || item.title;
}

function MtBody({ item }: { item: NewsItem }) {
  const toast = useToasts((s) => s.show);
  const [open, setOpen] = useState(false);
  const [wait, setWait] = useState<"idle" | "waiting" | "gave_up">("idle");      // 写しの機械: 正本が訳すのを待つ（数十秒おきに取り直し、5 分で止める）
  const body = useArticleTranslation(item.id, false).data?.body_ja || "";
  const got = useArticleTranslation(item.id, open, wait === "waiting" && !body ? WAIT_POLL_MS : false);
  const ask = useRequestTranslation(item.id);
  useEffect(() => {
    if (wait !== "waiting") return;
    const t = setTimeout(() => setWait("gave_up"), WAIT_GIVE_UP_MS);
    return () => clearTimeout(t);
  }, [wait]);
  return (
    <div className="mt-1" data-testid="mt-body">
      {!open ? (
        <button type="button" className="text-xs font-medium text-accent-700 underline dark:text-accent-300" onClick={() => setOpen(true)}>{item.mt?.body ? "本文の訳を見る" : "本文を訳す"}</button>
      ) : body ? (
        <div className="whitespace-pre-wrap text-xs leading-relaxed" lang="ja">
          {body}
          {got.data?.partial && <p className="mt-1 text-amber-700 dark:text-amber-400">{got.data.untranslated_mark} が付いた文は検査に通らなかったので原文のままです。</p>}
        </div>
      ) : wait === "waiting" ? (
        <p className="text-xs text-zinc-600 dark:text-zinc-400" role="status" data-testid="mt-waiting">正本（QNAP など）で訳しています。届いたら出ます。</p>
      ) : (
        <>
        {wait === "gave_up" && <p className="text-xs text-amber-700 dark:text-amber-400" data-testid="mt-gave-up">まだ届いていません。正本が動いているか確かめて、あとでもう一度押してください。</p>}
        <button type="button" disabled={ask.isPending || got.isLoading} className="text-xs font-medium text-accent-700 underline disabled:opacity-50 dark:text-accent-300"
          onClick={() => ask.mutate(undefined, { onSuccess: (r) => { if (r.pending_primary) setWait("waiting"); }, onError: (e) => toast(e instanceof Error ? e.message : "訳せませんでした", "error") })}>{ask.isPending ? "訳しています…（十数秒かかります）" : "本文を訳す"}</button>
        </>
      )}
    </div>
  );
}

export function TranslatedMark({ item }: { item: NewsItem }) {
  if (!item.translated && !item.mt) return null;
  const mt = item.mt;
  const label = mt ? (mt.hq ? "高品質の機械翻訳" : "機械翻訳") : "訳";
  return (
    <details className="nw-orig" data-testid={mt ? "mt-mark" : "translated-mark"}>
      <summary aria-label={`${label}（原文を見る）`}>{label}</summary>
      {mt?.title && mt.title !== item.title && <p lang="en" data-testid="mt-original-title">{item.title}</p>}
      {item.summary_original && <p lang="en">{item.summary_original}</p>}
      {mt && <p className="text-xs text-zinc-500">エンジン: {mt.engine}{mt.partial ? "（訳せなかった文があります）" : ""}</p>}
      {mt && <MtBody item={item} />}
    </details>
  );
}

/** 本文を取り出してある記事の印（本文はNoesisでは出さない。元のページを開く）。 */
export function BodyMark({ item }: { item: Pick<NewsItem, "has_body" | "via"> }) {
  const expert = useExpertOn();      // 「本文あり」の印はエキスパートのときだけ（利用者の決定 2026-12-01）
  if (!expert || (!item.has_body && !item.via)) return null;
  return (
    <>
      {item.has_body && <span className="nw-body" data-testid="body-mark" title="本文を取り出して保存してあります（下ごしらえと検索の質に使います。本文は元のページで読めます）">本文あり</span>}
      {item.via === "google_news" && <span className="nw-body" data-testid="via-mark" title="Google ニュース経由で取り込んだ記事です（2026-12-04 から新しくは取りません。記事は消していません）">Google ニュース経由</span>}
    </>
  );
}
