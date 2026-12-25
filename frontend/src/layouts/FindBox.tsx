import { useEffect, useRef, useState, type RefObject } from "react";
import { useMapSearch } from "../stores";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";

/** 殻の「探す」の入力欄（docs/UI-REDESIGN.md 2.2・段 4）。携帯は下の入力欄（flex の最後の段。fixed にしない）・PC は上の検索欄。
 *  - /find 以外: 押す（携帯）と /find へ。入力して送ると /find?q=。
 *  - /find: 語は URL の ?q= が正本。打つと 300ms 後に URL へ（履歴は積まない）。画面（pages/Find.tsx）は URL を読むだけ。
 *    かな漢字変換の途中（確定前）は 700ms 待つ（「え」「えー」「えーあ」と 1 打ごとに探さない。手を止めれば確定前でも探す）。確定したらすぐ。
 *  - 入力欄は /find へ移っても同じ要素のままなので、押したあとそのまま打てる（キーボードが閉じない）。
 *  - /map（段 5）: 「地図で探す」。語は地図と共有する（stores の useMapSearch）。地図は点を探して寄る（pages/KnowledgeMap.tsx）。送っても動かない（打つとすぐ探す）。
 *  /find のときだけ名前は「アーカイブ全体を検索」（以前のニュースの検索の名前を引き継ぐ）・testid は find-input。 */
const SEARCH = (
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden className="shrink-0 text-zinc-500"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
);

export function FindBox({ variant, inputRef }: { variant: "dock" | "top"; inputRef: RefObject<HTMLInputElement> }) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const onFind = pathname === "/find";
  const onMap = pathname === "/map";
  const mapQ = useMapSearch((s) => s.q);
  const setMapQ = useMapSearch((s) => s.setQ);
  const urlQ = onFind ? params.get("q") ?? "" : "";
  const [draft, setDraft] = useState(urlQ);
  const seen = useRef(urlQ);
  const [composing, setComposing] = useState(false);      // かな漢字変換の途中
  useEffect(() => {      // 画面の外から語が変わったとき（物の話題など）は入力欄も合わせる
    if (onFind && urlQ !== seen.current) { seen.current = urlQ; setDraft(urlQ); }
    if (!onFind) { seen.current = ""; setDraft(""); }
  }, [urlQ, onFind]);
  const q = draft.trim();
  useEffect(() => {      // /find で打った語は 300ms 後に URL へ
    if (!onFind || q === urlQ.trim()) return;
    const t = setTimeout(() => { seen.current = q; setParams(q ? { q } : {}, { replace: true }); }, composing ? 700 : 300);
    return () => clearTimeout(t);
  }, [draft, onFind, q, urlQ, setParams, composing]);
  const submit = () => {
    if (onMap) return;
    if (q === "") { if (!onFind) navigate("/find"); return; }
    seen.current = q;
    navigate(`/find?q=${encodeURIComponent(q)}`, { replace: onFind });
  };
  const dock = variant === "dock";
  return (
    <form role="search" data-testid={dock ? "find-dock" : "find-top"} onSubmit={(e) => { e.preventDefault(); submit(); }}
      className={dock ? "shrink-0 px-3 pb-2 pt-2" : "min-w-0 flex-1"}>
      <label className={`flex h-11 min-w-0 items-center gap-2 rounded-full border border-zinc-300 bg-white px-3.5 focus-within:border-accent-600 dark:border-zinc-700 dark:bg-zinc-900 ${dock ? "shadow-[0_10px_30px_-12px_rgb(24_24_27/.30)]" : "max-w-xl"}`}>
        {SEARCH}
        <input ref={inputRef} type="search" enterKeyHint="search" autoComplete="off" value={onMap ? mapQ : draft} maxLength={100}
          data-testid={onMap ? "map-search" : onFind ? "find-input" : dock ? "dock-input" : "top-search"}
          aria-label={onMap ? "地図で探す" : onFind ? "アーカイブ全体を検索" : "探す"} placeholder={onMap ? (dock ? "地図で探す" : "地図で探す（Ctrl+K）") : onFind ? "アーカイブ全体を検索" : dock ? "探す" : "探す（Ctrl+K）"}
          onFocus={() => { if (dock && !onFind && !onMap) navigate("/find"); }}
          onChange={(e) => (onMap ? setMapQ(e.target.value) : setDraft(e.target.value))}
          onCompositionStart={() => setComposing(true)} onCompositionEnd={() => setComposing(false)}
          className="min-w-0 flex-1 self-stretch bg-transparent text-base outline-none placeholder:text-zinc-500" />
      </label>
    </form>
  );
}
