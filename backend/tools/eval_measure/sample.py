"""sample: DB の本文のある記事から、ベンチマーク・価格・仕様の記事を層別に選んで JSONL に書く。

DB は読み取り専用で開く（mode=ro）。本文は news_body（zstd）を ztext で展開する。
層は本文の正規表現で付ける（bench: tok/s など速度の単位つきの数・price: 円・ドル・$ の金額・spec: GB・W・GHz などの
仕様の数）。1 つの記事が複数の層に当たるときは、まだ枠の残りが多い層へ入れる。乱数の種を固定すれば同じ選び方になる。
"""
from __future__ import annotations

import random
import re
import sqlite3
from pathlib import Path

from qnapnewshub import ztext

from .common import body_hash, write_jsonl

_NUM = r"\d[\d,]*(?:\.\d+)?"
STRATA: dict[str, re.Pattern[str]] = {
    "bench": re.compile(rf"{_NUM}\s*(?:tok(?:en)?s?\s*/\s*s(?:ec)?|t/s|tps)\b|\b(?:prefill|decode|pp\d+|tg\d+)\b[^\n]{{0,40}}{_NUM}", re.I),
    "price": re.compile(rf"(?:[$€£¥]\s?{_NUM})|(?:{_NUM}\s*(?:円|ドル|USD|JPY|EUR|dollars?)\b)|(?:{_NUM}\s*(?:円|ドル))", re.I),
    "spec": re.compile(rf"{_NUM}\s*(?:GB|GiB|MB|TB|W|GHz|MHz|mm|nm)\b"),
}


def parse_ratio(text: str) -> dict[str, float]:
    """"bench=3,price=1,spec=1" → 比。知らない層・負の値は ValueError。"""
    out: dict[str, float] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        key, _, val = part.partition("=")
        if key not in STRATA:
            raise ValueError(f"知らない層: {key}（{', '.join(STRATA)}）")
        out[key] = float(val)
        if out[key] < 0:
            raise ValueError("比は 0 以上")
    if not out or sum(out.values()) <= 0:
        raise ValueError("比が空")
    return out


def quotas(n: int, ratio: dict[str, float]) -> dict[str, int]:
    """合計がちょうど n になる整数の枠（最大剰余法）。"""
    total = sum(ratio.values())
    raw = {k: n * v / total for k, v in ratio.items()}
    out = {k: int(v) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - out[k], reverse=True)[: n - sum(out.values())]:
        out[k] += 1
    return out


def tags_of(body: str) -> list[str]:
    return [k for k, pat in STRATA.items() if pat.search(body)]


def open_ro(db_path: Path) -> sqlite3.Connection:
    p = Path(db_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"{p} がありません")
    return sqlite3.connect(f"file:{p}?mode=ro", uri=True)


def select(conn: sqlite3.Connection, n: int, ratio: dict[str, float], seed: int,
           min_chars: int = 300, max_chars: int = 30000) -> tuple[list[dict], dict]:
    rows = conn.execute(
        "SELECT i.id FROM news_items i JOIN news_body b ON b.item_id = i.id "
        "WHERE b.state = 1 AND i.dup_of IS NULL ORDER BY i.id").fetchall()
    ids = [r[0] for r in rows]
    random.Random(seed).shuffle(ids)
    want = quotas(n, ratio)
    got: dict[str, int] = {k: 0 for k in want}
    picked: list[dict] = []
    for item_id in ids:
        if all(got[k] >= want[k] for k in want):
            break
        # 先に層を見てから本文を読む（読むのは枠が残っている間だけ）
        title, blob = conn.execute(
            "SELECT i.title, b.body FROM news_items i JOIN news_body b ON b.item_id = i.id WHERE i.id = ?", (item_id,)).fetchone()
        try:
            body = ztext.unpack(blob)
        except ValueError:
            continue
        if not (min_chars <= len(body) <= max_chars):
            continue
        open_tags = [t for t in tags_of(body) if t in want and got[t] < want[t]]
        if not open_tags:
            continue
        stratum = max(open_tags, key=lambda t: (want[t] - got[t]) / max(want[t], 1))
        got[stratum] += 1
        picked.append({"article_id": item_id, "title": title, "stratum": stratum, "tags": tags_of(body),
                       "body_hash": body_hash(body), "body": body})
    picked.sort(key=lambda r: r["article_id"])
    return picked, {"wanted": want, "got": got}


def run(db_path: Path, out: Path, n: int, ratio: dict[str, float], seed: int,
        min_chars: int = 300, max_chars: int = 30000) -> dict:
    conn = open_ro(db_path)
    try:
        rows, info = select(conn, n, ratio, seed, min_chars, max_chars)
    finally:
        conn.close()
    write_jsonl(out, rows)
    info["written"] = len(rows)
    return info
