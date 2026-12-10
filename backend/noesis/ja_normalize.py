"""検索と表示のための日本語の寄せ（新旧字体・空白）。1 つの関数を、FTS の索引・問い合わせ・ページの原文の text_norm の全部が通る（表を 2 つ持たない）。

- NFKC（全角半角・互換文字）→ 旧字体を新字体へ（`data/kyuji_shinji.json`。形は {"變": "変", ...}。ControlDeck の担当が作る表と同じものへ後で差し替える。いまは見本の小さな表）
  → 仮名・漢字の間に入った空白を除く（OCR は「變 壓 器」のように字の間へ空白を入れる）。仮名遣い（ゐ・やうに）は変えない。
- fold_case=True（索引・問い合わせ）は小文字にする。表示用（text_norm）は大文字小文字を保つ。
- 表の読み込みは 1 回（ファイルの変更時刻が変わったら読み直す）。表が無い・壊れていれば、字の寄せは行わず（空白と NFKC だけ）続ける。
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

TABLE_PATH = Path(__file__).resolve().parent / "data" / "kyuji_shinji.json"
_CJK = "぀-ヿ㐀-鿿ｦ-ﾟ々ー"
_SPACE_IN_CJK = re.compile(f"(?<=[{_CJK}])[ \\t\\u3000]+(?=[{_CJK}])")
_cache: dict = {"mtime": None, "table": {}}


def table() -> dict[int, str]:
    try:
        mtime = TABLE_PATH.stat().st_mtime_ns
    except OSError:
        _cache.update(mtime=None, table={})
        return _cache["table"]
    if _cache["mtime"] != mtime:
        try:
            raw = json.loads(TABLE_PATH.read_text(encoding="utf-8"))
            _cache["table"] = {ord(k): v for k, v in raw.items() if isinstance(k, str) and len(k) == 1 and isinstance(v, str) and k != v} if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            _cache["table"] = {}
        _cache["mtime"] = mtime
    return _cache["table"]


def normalize(text: str, *, fold_case: bool = False) -> str:
    out = unicodedata.normalize("NFKC", text or "").translate(table())
    out = _SPACE_IN_CJK.sub("", out)
    return out.lower() if fold_case else out
