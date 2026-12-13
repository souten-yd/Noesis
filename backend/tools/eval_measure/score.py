"""score: gold.jsonl と、今の取り出し（measure_extract.analyze を同じ本文に流す）を比べて MEASUREMENT 5.2 の指標を出す。

合わせ方（測定どうしの対応づけ）:
  1. 値と単位を measure_vocab.normalize_unit で基準の単位・次元に揃える（GB と MB・円と JPY の表記ゆれを吸収。通貨は換算しない）。
  2. 同じ記事の中で、次元が同じ・値が相対誤差 1e-6 以内・原文の位置 [span_start, span_end) が重なる組を候補にする。
  3. 重なりの長さが大きい順に 1 対 1 で貪欲に対応づける（1 つの gold に対応するのは 1 つの取り出しだけ）。
  指標の語（metric_id）は対応づけには使わない（指標の違いは「結び付け」の誤りとして数える）。
  条件の比較: 同じ key で、値を measure_vocab.normalize_condition で寄せた完全一致（価格の currency だけ単位の正規化 canonical_unit を使う）。
  範囲の値（value_min・value_max）は gold が value 1 つで持つ前提で比べる（範囲は value が代表値の測定だけ合う）。

指標（対応づいた組 = matched）:
  - 数値 Precision = matched / 取り出しの数、Recall = matched / gold の数。
  - 条件 Precision = 対応づいた組で、取り出した条件のうち gold に同じ key・値があるものの割合。条件 Recall も併記。
  - 結び付けの正確さ = 対応づいた組のうち、指標が gold と同じで、取り出した条件に間違い（gold に無い key・値）が 1 つも無い組の割合。
    条件の取りこぼしは結び付けの誤りに数えない（Recall の側に出る）。
    gold の指標が取り出しの語彙（measure_vocab.METRIC_VOCAB）に無い測定（bandwidth・length・capacity など、
    取り出しが出し得ない名前）は、指標の一致を問わず、条件の誤りだけを見る（出せない名前との不一致は結び付けの誤りでない）。
  - 原文に無い条件 = 取り出した条件のうち、位置の範囲が本文に無い、または範囲の中に条件の語が無いものの数（全取り出しが対象）。
  - 別の測定の誤った統合 = 対応づいた取り出しの誤った条件のうち、同じ記事の別の gold 測定が持つ（同じ key・値の）条件である組の数。
    別の測定の条件が混ざった印（MEASUREMENT 0 章の P1・P4）。
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Callable

from noesis import measure_extract as mx
from noesis import measure_vocab as mv

from .common import read_jsonl

TARGETS = {  # MEASUREMENT 5.2（暫定）
    "number_precision": 0.95, "number_recall": 0.90, "cond_precision": 0.95, "binding_accuracy": 0.95,
    "ungrounded_conds": 0, "merge_errors": 0,
}
DETAIL_LIMIT = 300


def cond_norm(key: str, text: object) -> str:
    return mv.fold(mv.canonical_unit(text)) if key == "currency" else mv.normalize_condition(key, text)


def _qty(m: dict) -> tuple[float, str] | None:
    try:
        v, _unit, dim = mv.normalize_unit(m["value"], m.get("unit") or m.get("unit_text") or "")
    except (ValueError, KeyError, TypeError):
        return None
    return v, dim


def _overlap(a: dict, b: dict) -> int:
    try:
        return min(a["span_end"], b["span_end"]) - max(a["span_start"], b["span_start"])
    except TypeError:
        return 0


def match(gold: list[dict], ext: list[dict]) -> list[tuple[dict, dict]]:
    """上の 1〜3 の合わせ方。(gold, 取り出し) の組を返す。"""
    cands = []
    for gi, g in enumerate(gold):
        gq = _qty(g)
        if gq is None:
            continue
        for ei, e in enumerate(ext):
            eq = _qty(e)
            if eq is None or eq[1] != gq[1] or not math.isclose(eq[0], gq[0], rel_tol=1e-6, abs_tol=1e-9):
                continue
            ov = _overlap(g, e)
            if ov > 0:
                cands.append((ov, gi, ei))
    cands.sort(key=lambda t: (-t[0], t[1], t[2]))
    used_g: set[int] = set()
    used_e: set[int] = set()
    pairs = []
    for _ov, gi, ei in cands:
        if gi in used_g or ei in used_e:
            continue
        used_g.add(gi)
        used_e.add(ei)
        pairs.append((gold[gi], ext[ei]))
    return pairs


def _cset(m: dict) -> set[tuple[str, str]]:
    return {(c["key"], cond_norm(c["key"], c.get("value_text"))) for c in m.get("conds") or []}


def _ungrounded(body: str, cond: dict) -> bool:
    a, b = cond.get("span_start"), cond.get("span_end")
    if not isinstance(a, int) or not isinstance(b, int) or not 0 <= a < b <= len(body):
        return True
    return mv.fold(cond.get("value_text")) not in mv.fold(body[a:b])


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def score(samples: dict[int, dict], gold: list[dict], analyze: Callable[..., dict] = mx.analyze) -> dict:
    t = {"gold": 0, "ext": 0, "matched": 0, "ext_conds": 0, "conds_ok": 0, "gold_conds": 0, "conds_found": 0,
         "binding_ok": 0, "cond_clean": 0, "metric_ok": 0, "ungrounded": 0, "merge": 0}
    strata: dict[str, dict[str, int]] = {}
    details: dict[str, list] = {"missed": [], "extra": [], "wrong_conds": [], "ungrounded": [], "merge": []}
    seconds = 0.0
    for rec in gold:
        s = samples[rec["article_id"]]
        body = s["body"]
        t0 = time.perf_counter()
        ext = analyze(body)["measurements"]
        seconds += time.perf_counter() - t0
        g_list = rec.get("measurements") or []
        pairs = match(g_list, ext)
        matched_g = {id(g) for g, _ in pairs}
        matched_e = {id(e) for _, e in pairs}
        st = strata.setdefault(s.get("stratum", ""), {"gold": 0, "ext": 0, "matched": 0})
        st["gold"] += len(g_list)
        st["ext"] += len(ext)
        st["matched"] += len(pairs)
        t["gold"] += len(g_list)
        t["ext"] += len(ext)
        t["matched"] += len(pairs)
        where = {"article_id": rec["article_id"]}
        details["missed"] += [{**where, "id": g.get("id"), "value_text": g.get("value_text"), "unit": g.get("unit"),
                               "metric_id": g.get("metric_id")} for g in g_list if id(g) not in matched_g]
        details["extra"] += [{**where, "value_text": e.get("value_text"), "unit": e.get("unit"), "metric_id": e.get("metric_id"),
                              "span": [e.get("span_start"), e.get("span_end")]} for e in ext if id(e) not in matched_e]
        for e in ext:                                   # 原文に無い条件は取り出し全部が対象
            for c in e.get("conds") or []:
                if _ungrounded(body, c):
                    t["ungrounded"] += 1
                    details["ungrounded"].append({**where, "key": c["key"], "value_text": c.get("value_text")})
        for g, e in pairs:
            gc, ec = _cset(g), _cset(e)
            wrong = ec - gc
            t["ext_conds"] += len(ec)
            t["conds_ok"] += len(ec & gc)
            t["gold_conds"] += len(gc)
            t["conds_found"] += len(ec & gc)
            metric_ok = g.get("metric_id") not in mv.METRIC_VOCAB or e.get("metric_id") == g.get("metric_id")
            t["cond_clean"] += 0 if wrong else 1      # 指標を問わず、誤った条件が無い組（指標の名前の食い違いと条件の食い違いを分けて見る）
            t["metric_ok"] += 1 if metric_ok else 0
            if metric_ok and not wrong:
                t["binding_ok"] += 1
            for key, val in sorted(wrong):
                details["wrong_conds"].append({**where, "value_text": g.get("value_text"), "key": key, "got": val,
                                               "gold": sorted(v for k, v in gc if k == key)})
                if any((key, val) in _cset(o) for o in g_list if o is not g):
                    t["merge"] += 1
                    details["merge"].append({**where, "value_text": g.get("value_text"), "key": key, "got": val})
    p, r = _ratio(t["matched"], t["ext"]), _ratio(t["matched"], t["gold"])
    result = {
        "articles": len(gold), "gold_measurements": t["gold"], "extracted_measurements": t["ext"], "matched": t["matched"],
        "number_precision": p, "number_recall": r,
        "number_f1": round(2 * p * r / (p + r), 4) if p and r else None,
        "cond_precision": _ratio(t["conds_ok"], t["ext_conds"]), "cond_recall": _ratio(t["conds_found"], t["gold_conds"]),
        "binding_accuracy": _ratio(t["binding_ok"], t["matched"]),
        "binding_conds_only": _ratio(t["cond_clean"], t["matched"]), "metric_agree": _ratio(t["metric_ok"], t["matched"]),
        "ungrounded_conds": t["ungrounded"], "merge_errors": t["merge"],
        "by_stratum": {k: {**v, "precision": _ratio(v["matched"], v["ext"]), "recall": _ratio(v["matched"], v["gold"])}
                       for k, v in sorted(strata.items())},
        "analyze_seconds": round(seconds, 3),
        "details_truncated": any(len(v) > DETAIL_LIMIT for v in details.values()),
        "details": {k: v[:DETAIL_LIMIT] for k, v in details.items()},
    }
    return result


def _fmt(v: object) -> str:
    return "—" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def _meets(key: str, value: object) -> str:
    if value is None:
        return "—"
    target = TARGETS[key]
    return "達成" if (value <= target if key in ("ungrounded_conds", "merge_errors") else value >= target) else "未達"


def table(r: dict) -> str:
    rows = [("数値 Precision", "number_precision"), ("数値 Recall", "number_recall"), ("条件 Precision", "cond_precision"),
            ("結び付けの正確さ", "binding_accuracy"), ("原文に無い条件の数", "ungrounded_conds"), ("別の測定の誤った統合", "merge_errors")]
    out = [f"# 取り出しの評価（gold {r['gold_measurements']} 測定・{r['articles']} 記事。取り出し {r['extracted_measurements']}・対応 {r['matched']}）", "",
           "| 項目 | 値 | 目標（暫定） | 判定 |", "|---|---|---|---|"]
    for label, key in rows:
        out.append(f"| {label} | {_fmt(r[key])} | {'≤' if key in ('ungrounded_conds', 'merge_errors') else '≥'} {TARGETS[key]} | {_meets(key, r[key])} |")
    out += ["", f"条件 Recall {_fmt(r['cond_recall'])}・数値 F1 {_fmt(r['number_f1'])}・取り出しの CPU 時間 {r['analyze_seconds']} 秒", "",
            "| 層 | gold | 取り出し | 対応 | Precision | Recall |", "|---|---|---|---|---|---|"]
    for k, v in r["by_stratum"].items():
        out.append(f"| {k or '（不明）'} | {v['gold']} | {v['ext']} | {v['matched']} | {_fmt(v['precision'])} | {_fmt(v['recall'])} |")
    d = r["details"]
    out += ["", f"取りこぼし {len(d['missed'])}・余計 {len(d['extra'])}・誤った条件 {len(d['wrong_conds'])}・原文に無い条件 {len(d['ungrounded'])}"
                f"・誤った統合 {len(d['merge'])}（詳細は JSON。{DETAIL_LIMIT} 件で切る）"]
    return "\n".join(out) + "\n"


def run(sample_path, gold_path, out_json, out_md, analyze: Callable[..., dict] = mx.analyze) -> dict:
    samples = {s["article_id"]: s for s in read_jsonl(sample_path)}
    gold = read_jsonl(gold_path)
    missing = [g["article_id"] for g in gold if g["article_id"] not in samples]
    if missing:
        raise ValueError(f"gold の記事が sample に無い: {missing[:5]}")
    result = score(samples, gold, analyze)
    Path(out_json).expanduser().write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    Path(out_md).expanduser().write_text(table(result), encoding="utf-8")
    return result
