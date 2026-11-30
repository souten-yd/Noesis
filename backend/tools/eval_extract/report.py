"""結果を日本語の Markdown にする。一致の判定の規則と限界を必ず出力に書く。"""
from __future__ import annotations

from datetime import datetime, timezone

from .score import ARTICLE_BUCKETS

RULES = """\
## 一致の判定の規則と限界

**規則**（`tools/eval_extract/names.py` が唯一の定義。試験 `test_eval_extract.py` が固定）
- 名前の正規化は取り込みと同じ `extract.normalize_key`（NFKC・小文字・文字と数字だけ。記号・空白・中点を除く）。括弧の中を除いた形・括弧の中・先頭の冠詞 the も同じ物の表記として扱う。2 文字未満のキーは使わない。
- 物の一致＝正解の物の表記（名前・別名）と、DB の物の表記（名前・別名・名寄せで消えた物の名前・Wikidata の名前と別名）が 1 つでも同じキー。**部分文字列では一致にしない**。
- 種類の正しさは、一致した物だけで、種類の文字列が同じか（`other` は「不明」で、正解の種類と違えば不一致に数える）。
- 関係の一致＝両端の物が（上の対応で）正解の物で、述語が同じで、向きが同じ（competes・contradicts は向きなし）。述語違い・向き違いは別に数える。DB の関係はこの記事の文書に根拠（evidences）があるものだけ。co_occurs は集計が作るので除く。
- 主張は再現率だけ（正解の主張に数字があるとき、同じ記事の DB の主張に数字の半分以上が出るか）。

**限界**
- 正解は 1 人（Claude）が原文を読んで付けた小標本。割合の幅は広い（60 記事規模）。数字は「誤り 38%」のような目視の評価と同じ精度ではなく、**前後の比較の物差し**として使う。
- 正解は「記事の主題に関わる固有の物」だけを拾っている。DB の物が正解に無くても、本当は妥当な副次的な物のことがある。よって **精度は下限**、「正解に無い（原文に出る）」は誤りと断定できない。
- 一般語の分類はヒューリスティック（英字だけで全部小文字の語・仮名と漢字だけの短い語）で、疑いにとどまる。媒体名は DB 全体の取得元の名前と URL のホスト名から作る。
- 抽出器への入力は題＋抜粋だけ（本文は一部の記事の頭だけ）。正解は本文全体から付けたので、再現率には入力に無い物も含まれる。そこで「題＋抜粋に出る正解の物だけ」の再現率も別に出す。
- 正解の作成は DB の抽出結果を見ずに行った（注釈を先に全部作ってから測った）。
"""


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _row(*cells) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def _table(head: list[str], rows: list[list]) -> list[str]:
    return [_row(*head), "|" + "|".join("---" for _ in head) + "|", *[_row(*r) for r in rows]]


def _core(title: str, s: dict) -> list[str]:
    e, r = s["entity"], s["relation"]
    lines = [f"### {title}（{s['articles']} 記事）", ""]
    lines += _table(["指標", "値", "内訳"], [
        ["物 適合率 P", pct(e["p"]), f"{e['tp']} / DB の物 {e['db']}"],
        ["物 再現率 R", pct(e["r"]), f"{e['tp']} / 正解の物 {e['gold']}"],
        ["物 F1", pct(e["f1"]), ""],
        ["物 再現率（題＋抜粋に出る正解の物だけ）", pct(s["entity_reach"]["r"]), f"{s['entity_reach']['hit']} / {s['entity_reach']['gold']}"],
        ["種類の正しさ（一致した物のうち）", pct(s["type"]["ok"] / s["type"]["n"]) if s["type"]["n"] else "-", f"{s['type']['ok']} / {s['type']['n']}（DB が other: {s['type']['db_other']}）"],
        ["関係 適合率 P（厳密）", pct(r["p"]), f"{r['tp']} / DB の関係 {r['db']}"],
        ["関係 再現率 R（厳密）", pct(r["r"]), f"{r['tp']} / 正解の関係 {r['gold']}"],
        ["関係 適合率 P（両端が正解の物のとき）", pct(s["relation_both_ends"]["p"]), f"{s['relation_both_ends']['tp']} / {s['relation_both_ends']['n']}"],
        ["関係 P・R（述語・向きを問わず 2 物の組だけ）", f"P {pct(s['relation_pair']['p'])} / R {pct(s['relation_pair']['r'])}", ""],
        ["関係 再現率（両端の物を拾えた正解の関係だけ）", pct(s["relation_recall_given_ends"]["r"]), f"{s['relation_recall_given_ends']['hit']} / {s['relation_recall_given_ends']['n']}"],
        ["関係 根拠なし（記事の根拠が原文に照合できない）", pct(s["relation_ungrounded"]["n"] / s["relation_ungrounded"]["of"]) if s["relation_ungrounded"]["of"] else "-",
         f"{s['relation_ungrounded']['n']} / {s['relation_ungrounded']['of']}"],
        ["主張 再現率（数字のある正解の主張）", pct(s["claims"]["r"]), f"{s['claims']['hit']} / {s['claims']['gold_with_numbers']}（正解の主張 {s['claims']['gold']}・DB の主張 {s['claims']['db']}）"],
    ])
    return lines + [""]


def render(result: dict) -> str:
    L: list[str] = []
    meta = result["meta"]
    L += [f"# 物と関係の抽出の質（eval-extract）", "",
          f"- 実行: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
          f"- DB: `{meta['db']}`（読み取り専用）・正解: `{meta['gold']}`",
          f"- 対象: 正解 {meta['n_ok']} 記事（保留 {meta['n_hold']} 件は除外）。DB に物が 1 つも無い記事: {meta['no_extract']} 件（未処理の疑い）",
          f"- 本文の hash が正解と違う記事: {meta['sha_mismatch']} 件",
          f"- 分け方: {({'all': '全部', 'dev': '開発用（id 昇順の偶数番目）', 'confirm': '確認用（id 昇順の奇数番目）'}).get(meta.get('split', 'all'), meta.get('split'))}・関係の確かさの下限: {meta.get('min_conf', 0.0)}", ""]
    L += _core("全体", result["all"])
    for key, label in (("en", "英語"), ("ja", "日本語")):
        if key in result["by_lang"]:
            L += _core(label, result["by_lang"][key])
    s = result["all"]
    L += ["## 物の誤りの分類（DB の物を分類。全体）", ""]
    total = s["entity"]["db"]
    L += _table(["分類", "件数", "DB の物に占める割合"], [[k, v, pct(v / total) if total else "-"] for k, v in s["entity_classes"].most_common()]) + [""]
    L += ["## 物の記事数別（DB の物の article_count）", ""]
    rows = []
    for _lo, _hi, label in ARTICLE_BUCKETS:
        b = s["entity_buckets"][label]
        rows.append([label, b["n"], pct(b["tp"] / b["n"]) if b["n"] else "-", pct(b["type_ok"] / b["tp"]) if b["tp"] else "-",
                     "、".join(f"{k} {v}" for k, v in b["classes"].most_common()) or "-"])
    L += _table(["記事数", "DB の物", "適合率 P", "種類の正しさ", "誤りの内訳"], rows) + [""]
    L += ["## 正解の種類別の再現率", ""]
    L += _table(["正解の種類", "正解の物", "拾えた", "再現率"], [[t, n, h, pct(h / n) if n else "-"] for t, (n, h) in s["recall_by_type"].items()]) + [""]
    if s["type"]["confusion"]:
        L += ["### 種類違いの内訳（正解 → DB）", ""]
        L += _table(["正解", "DB", "件数"], [[g, d, n] for (g, d), n in s["type"]["confusion"].most_common(12)]) + [""]
    L += ["## 関係の誤りの分類（DB の関係）", ""]
    nrel = s["relation"]["db"]
    L += _table(["分類", "件数", "割合"], [[k, v, pct(v / nrel) if nrel else "-"] for k, v in s["relation_classes"].most_common()]) + [""]
    L += ["### 述語ごと", ""]
    L += _table(["述語", "DB の関係", "一致", "適合率 P", "正解の関係", "拾えた", "再現率 R"],
                [[p, v["db"], v["tp"], pct(v["tp"] / v["db"]) if v["db"] else "-", v["gold"], v["gold_hit"], pct(v["gold_hit"] / v["gold"]) if v["gold"] else "-"]
                 for p, v in s["relation_by_pred"].items()]) + [""]
    L += ["## 確かさ（confidence）の閾値ごとの関係の P・R", ""]
    vals = s["conf_values"]
    L += [f"DB の関係の確かさの値: {', '.join(str(v) for v in vals)}" + ("（**1 種類だけ。確かさは良し悪しを区別しない**）" if len(vals) <= 1 else ""), ""]
    L += _table(["閾値（以上）", "関係の数", "一致", "適合率 P", "再現率 R"], [[t["t"], t["n"], t["tp"], pct(t["p"]), pct(t["r"])] for t in s["conf_table"]]) + [""]
    L += ["### 記事ごとの根拠の段階（evidences.tier）で絞ったとき", ""]
    L += _table(["絞り方", "関係の数", "一致", "適合率 P", "再現率 R"], [[t["label"], t["n"], t["tp"], pct(t["p"]), pct(t["r"])] for t in s["tier_table"]]) + [""]
    L += ["## 記事ごと", ""]
    rows = []
    for a in result["articles"]:
        tp = sum(1 for e in a["ents"] if e["class"] == "一致")
        rt = sum(1 for r in a["rels"] if r["class"] == "一致")
        rows.append([a["id"], a["lang"], a["title"][:36].replace("|", "/"), a["gold_n"], len(a["ents"]), tp, len(a["grel"]), len(a["rels"]), rt])
    L += _table(["id", "言語", "題", "正解の物", "DB の物", "一致", "正解の関係", "DB の関係", "一致"], rows) + [""]
    L += ["## 取りこぼした正解の物（例）", ""]
    miss = [(a["id"], n) for a in result["articles"] for n, h in zip(a["gold_names"], a["gold_hit"]) if not h]
    L += [f"- {i}: {n}" for i, n in miss[:40]] + ([f"- …ほか {len(miss) - 40} 件"] if len(miss) > 40 else []) + [""]
    L += ["## 誤りの例（分類ごと 6 件まで）", ""]
    by_cls: dict[str, list] = {}
    for a in result["articles"]:
        for e in a["ents"]:
            if e["class"] != "一致":
                by_cls.setdefault(e["class"], []).append(f"{a['id']}: {e['name']}（{e['type']}・記事数 {e['article_count']}）")
    for k, v in by_cls.items():
        L += [f"- {k}: " + " ／ ".join(v[:6])]
    L += [""]
    L += [RULES]
    return "\n".join(L)
