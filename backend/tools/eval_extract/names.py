"""名前の正規化と一致の判定（eval-extract の物差しの心臓部）。

規則は 1 か所（ここ）だけ。試験（tests/test_eval_extract.py）がこの規則を固定する。

- 正規化のキー: `extract.normalize_key`（NFKC・小文字・文字と数字だけ。記号・空白・中点を除く）をそのまま使う（取り込み側と同じ規則で測る）。
- 表記の変種 `variants()`: 名前そのもの・括弧の中を除いたもの・括弧の中・先頭の冠詞 the を除いたもの。全角括弧・半角括弧どちらも。長さ 2 文字未満のキーは使わない（1 文字の偶然の一致を防ぐ）。
- 物の一致: DB の物の表記の集合（名前・別名・名寄せで消えた物の名前・Wikidata の名前と別名）と、正解の物の表記の集合（名前・別名）が 1 つでも同じキーを持てば一致。
  部分文字列では一致にしない（断片・複合は誤りの分類で別に数える）。
"""
from __future__ import annotations

import re

from qnapnewshub import extract

MIN_KEY = 2
_PAREN = re.compile(r"[(（\[【]([^()（）\[\]【】]*)[)）\]】]")
_THE = re.compile(r"^\s*the\s+", re.I)


def key(name: str) -> str:
    return extract.normalize_key(name)


def variants(name: str) -> set[str]:
    """名前から作る正規化キーの集合（空・短すぎるキーは入れない）。"""
    raw = str(name or "")
    out = {key(raw), key(_THE.sub("", raw))}
    outer = _PAREN.sub(" ", raw)
    if outer.strip() != raw.strip():
        out |= {key(outer), key(_THE.sub("", outer))}
        out |= {key(m) for m in _PAREN.findall(raw)}
    return {k for k in out if len(k) >= MIN_KEY}


def surface_keys(names) -> set[str]:
    out: set[str] = set()
    for n in names:
        out |= variants(n)
    return out


def same_thing(a: set[str], b: set[str]) -> bool:
    return bool(a & b)


def relation_of_keys(db_key: str, gold_keys: set[str]) -> str:
    """一致しなかった DB の物の名前キーと正解の表記の関係。
    "fragment"＝DB の名前が正解の表記の一部（断片）／"compound"＝DB の名前が正解の表記を含む（複合・言い回し付き）／""＝どちらでもない。"""
    if len(db_key) < MIN_KEY:
        return ""
    for g in gold_keys:
        if g != db_key and len(g) >= MIN_KEY:
            if db_key in g:
                return "fragment"
    for g in gold_keys:
        if g != db_key and len(g) >= MIN_KEY and g in db_key:
            return "compound"
    return ""


_LATIN = re.compile(r"[A-Za-z]")
_CJK_PROPER = re.compile(r"[゠-ヿ0-9A-Za-z]")      # カタカナ・数字・英字を含む名前は固有の名前の可能性が高い


def looks_generic(name: str) -> bool:
    """一般語の疑い（ヒューリスティック。限界は出力に書く）。
    英字のみで先頭が小文字・全部小文字の語、または仮名・漢字だけで英数字・カタカナを含まない短い語。"""
    n = str(name or "").strip()
    if not n:
        return False
    if _LATIN.search(n) and not re.search(r"[^\x00-\x7f]", n):
        return n[0].islower() and n == n.lower() and not re.search(r"\d", n)
    return not _CJK_PROPER.search(n) and len(n) <= 4
