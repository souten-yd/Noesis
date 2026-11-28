"""S2（MEASUREMENT 3 章）: 構造ブロックから位置つきの候補を全部拾う。

数値・指標の語・条件の語・物の名前を「最初の 1 つだけ」ではなく全部集める。
``measure_quantity`` / ``measure_vocab`` の規則を使い、新しい依存・外部通信はしない。
位置は ``parse_blocks`` と同じく元の本文の文字位置（絶対位置）で、
``text[candidate["start"]:candidate["end"]]`` で原文を取り直せる。

``budget`` は 3.3 の適応の予算。規則・表で確定しなかった測定の数だけを引数にし、
表・JSON 由来の分は呼び側で数えない。単位は値の直後（価格は直前も可）だけを読む。
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any, Callable

from qnapnewshub import measure_quantity as mq
from qnapnewshub import measure_vocab as mv

# 3.3 の予算（上限はMEASUREMENT 3.3 の 4,000 文字・LLM 1 回分）。
BUDGET_PER_MEASURE = 400
BUDGET_MAX_CHARS = 4000
BUDGET_MAX_CALLS = 1

# 単位表は measure_vocab.UNIT_DIM。長い語を先に試して tok/s を s に分割しない。
_UNIT_KEYS = sorted(mv.UNIT_DIM, key=len, reverse=True)
_UNIT_AFTER = re.compile(r"\s*(" + "|".join(re.escape(u) for u in _UNIT_KEYS) + r")(?![\w/])", re.I)
_UNIT_BEFORE = re.compile(r"(?:(?:USD|EUR|GBP|JPY|\$|€|£|¥|円)\s*)$", re.I)
_UNIT_DISPLAY = {
    "b": "B", "kb": "KB", "mb": "MB", "gb": "GB", "tb": "TB",
    "kib": "KiB", "mib": "MiB", "gib": "GiB",
    "usd": "USD", "eur": "EUR", "gbp": "GBP", "jpy": "JPY",
    "mw": "mW", "w": "W", "kw": "kW", "mhz": "MHz", "ghz": "GHz", "hz": "Hz",
    "min": "min", "h": "h", "s": "s",
}
# 数字を含む製品名・量子化・版番号の中の数は測定の値ではない（RTX 4070 Ti の 4070 など）。
_NAME_KEYS = ("hw", "quant", "engine", "backend")
_MODEL_PARAM = re.compile(r"(?<![A-Za-z0-9])(?:\d+(?:\.\d+)?[BM]|A\d+[BM])(?![A-Za-z0-9])")
_BEFORE_NAME = re.compile(r"([A-Za-z][A-Za-z0-9]*(?:[ ._-]+[A-Za-z0-9]+)*)[ ._-]*\s*$")


def _mapper(block: dict[str, Any]) -> Callable[[int], int]:
    """NFKC 正規化後の位置 → そのブロックの元の文字位置。"""
    text = block["text"]
    bounds = [len(mq.normalized(text[:i])) for i in range(len(text) + 1)]

    def at(pos: int) -> int:
        pos = max(0, min(pos, bounds[-1]))
        return min(bisect_right(bounds, pos) - 1, len(text))

    return at


def _source(block: dict[str, Any], at: Callable[[int], int], start: int, end: int):
    a, b = block["start"] + at(start), block["start"] + at(end)
    return a, b, block["text"][at(start):at(end)]


def _name_spans(s: str, known_names: list[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for key in _NAME_KEYS:
        pat = mv.COND_PATTERNS.get(key)
        if pat is not None:
            spans.extend(m.span() for m in pat.finditer(s))
    pat = mv.COND_PATTERNS.get("version")
    if pat is not None:
        spans.extend(m.span() for m in pat.finditer(s))
    # モデル名の-Version と参数（Llama 3.2 3B など）は条件であって測定値ではない。
    # 前の名前らしい句もまとめて名前の範囲にする（3.2 を数値にしない）。
    for m in _MODEL_PARAM.finditer(s):
        spans.append(m.span())
        before = _BEFORE_NAME.search(s, 0, m.start())
        if before:
            spans.append(before.span(1))
    for name in known_names or []:
        needle = mq.normalized(name)
        if not needle:
            continue
        start = 0
        while True:
            i = s.find(needle, start)
            if i < 0:
                break
            spans.append((i, i + len(needle)))
            start = i + len(needle)
    return spans


def _unit(s: str, start: int, end: int):
    """値の直後（無ければ直前）の単位を (表示, 原文の相対位置) で返す。"""
    after = _UNIT_AFTER.match(s, end)
    if after:
        return _UNIT_DISPLAY.get(after.group(1).casefold(), after.group(1)), after.span(1)
    before = _UNIT_BEFORE.search(s, 0, start)
    if before:
        raw = before.group(0)
        lead = len(raw) - len(raw.lstrip())
        shown = raw.strip()
        return _UNIT_DISPLAY.get(shown.casefold(), shown), (before.start() + lead, before.end())
    return "", None


def candidates(blocks: list[dict[str, Any]], known_names: list[str] | None = None) -> dict[str, list[dict]]:
    """ブロック列から numbers / metrics / conditions / subjects の候補を全部返す。

    known_names が空のときだけ、model_params（35B・A3B など）の直前の
    「英数字と - の語」を対象の候補にする。
    """
    numbers: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    conditions: list[dict[str, Any]] = []
    subjects: list[dict[str, Any]] = []
    names = list(known_names or [])

    for block in blocks:
        text = block.get("text", "")
        if not text:
            continue
        s = mq.normalized(text)
        at = _mapper(block)
        bid = block.get("id", "")
        spans = _name_spans(s, names)

        # 数値（範囲・近似は scalar_tokens が除く）。製品名の中の数は拾わない。
        for m in mq.scalar_tokens(text):
            if any(a < m.end() and m.start() < b for a, b in spans):
                continue
            unit, unit_span = _unit(s, m.start(), m.end())
            start, end, value_text = _source(block, at, m.start(), m.end())
            unit_text = ""
            if unit_span is not None:
                _, _, unit_text = _source(block, at, unit_span[0], unit_span[1])
            try:
                value = float(mq.decimal_value(m.group()))
            except ValueError:
                continue
            numbers.append({"value": value, "value_text": value_text, "unit": unit,
                            "unit_text": unit_text, "start": start, "end": end, "block_id": bid})

        # 指標の語（prefill / decode / TTFT / TPOT / ITL / 合計 / スコア / 価格 など）。
        for metric_id, pat in mv.METRIC_RULES.items():
            for m in pat.finditer(s):
                if m.start() == m.end():
                    continue
                start, end, matched = _source(block, at, m.start(), m.end())
                metrics.append({"metric_id": metric_id, "text": matched, "start": start,
                                "end": end, "block_id": bid})

        # 条件の語（measure_vocab の規則。位置は正規化後のものを元に戻す）。
        for cond in mv.condition_candidates_at(text):
            start, end, _ = _source(block, at, cond["start"], cond["end"])
            conditions.append({"key": cond["key"], "value_text": cond["text"],
                               "value_norm": cond["norm"], "start": start, "end": end,
                               "block_id": bid})

        # 物の名前（呼び側が知っている名前は字句どおり。無いときは model_params の前）。
        if names:
            for name in names:
                needle = mq.normalized(name)
                if not needle:
                    continue
                at_pos = 0
                while True:
                    i = s.find(needle, at_pos)
                    if i < 0:
                        break
                    start, end, matched = _source(block, at, i, i + len(needle))
                    subjects.append({"text": matched, "start": start, "end": end, "block_id": bid})
                    at_pos = i + len(needle)
        else:
            for m in _MODEL_PARAM.finditer(s):
                before = _BEFORE_NAME.search(s, 0, m.start())
                if not before:
                    continue
                start, end, matched = _source(block, at, before.start(1), before.end(1))
                subjects.append({"text": matched, "start": start, "end": end, "block_id": bid})

    def dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple] = set()
        unique: list[dict[str, Any]] = []
        for item in items:
            marker = (item["block_id"], item["start"], item["end"], item.get("metric_id", ""))
            if marker in seen:
                continue
            seen.add(marker)
            unique.append(item)
        return unique

    return {"numbers": dedupe(numbers), "metrics": dedupe(metrics),
            "conditions": dedupe(conditions), "subjects": dedupe(subjects)}


def budget(ambiguous_count: int) -> dict[str, int]:
    """3.3: 曖昧な測定 × 周りの文（400 文字）を 4,000 文字・LLM 1 回までに抑える。"""
    count = max(0, int(ambiguous_count))
    chars = min(count * BUDGET_PER_MEASURE, BUDGET_MAX_CHARS)
    return {"ambiguous": count, "chars": chars,
            "calls": BUDGET_MAX_CALLS if chars else 0}
