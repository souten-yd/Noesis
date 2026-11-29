"""eval_measure の共通部分: JSONL の読み書き・本文の hash・原文の位置の探し方。

位置の揃えは measure_extract.align（NFKC・大文字小文字・空白を寄せる）をそのまま使う。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable, Iterator

from qnapnewshub import measure_extract as mx
from qnapnewshub import measure_vocab as mv


def read_jsonl(path: Path | str) -> list[dict]:
    out: list[dict] = []
    with Path(path).expanduser().open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{n} が JSON として読めません") from exc
    return out


def write_jsonl(path: Path | str, rows: Iterable[dict], *, append: bool = False) -> int:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with p.open("a" if append else "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def body_hash(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


def occurrences(text: str, needle: str, start: int = 0) -> Iterator[tuple[int, int]]:
    """needle の出現を全部（重ならない順に）返す。揃えは mx.align（寄せた一致を含む）。"""
    at = start
    while True:
        hit = mx.align(text, needle, at)
        if hit is None:
            return
        yield hit
        at = hit[1]


def locate(text: str, needle: str, context: str = "", near: int | None = None) -> tuple[tuple[int, int] | None, bool]:
    """(位置 | None, 曖昧か)。context（needle を含む原文の引用）があればその中だけを探す。

    context が原文に無い・context の中に needle が無ければ None（作り話の位置を認めない）。
    context が無いときは全出現から near に最も近いものを採り、出現が複数なら曖昧とする。
    """
    if not needle:
        return None, False
    if context:
        ctx = mx.align(text, context)
        if ctx is None:
            return None, False
        hit = mx.align(text, needle, ctx[0])
        if hit is None or hit[1] > ctx[1]:
            return None, False
        return hit, False
    hits = list(occurrences(text, needle))
    if not hits:
        return None, False
    if near is not None:
        return min(hits, key=lambda h: abs(h[0] - near)), len(hits) > 1
    return hits[0], len(hits) > 1


def same_text(a: object, b: object) -> bool:
    """表記ゆれ（全半角・大小・空白）を寄せた一致。"""
    return mv.fold(a) == mv.fold(b)
