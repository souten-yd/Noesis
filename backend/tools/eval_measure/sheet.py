"""verify-sheet（人が原文と照らす表と gold の雛形）と check-gold（gold の検証）。

gold.jsonl の形（1 行 = 1 記事）:
  {"article_id": int, "body_hash": str, "reviewed": true, "removed": 消した数, "note": "",
   "measurements": [{"id": "a12-1", "subject_text", "metric_id", "metric_text", "value": 数, "value_text", "unit",
                     "unit_text", "span_start", "span_end", "stat", "method", "scenario",
                     "conds": [{"key", "value_text", "span_start", "span_end"}],
                     "review": "ok|fixed|added"}]}
- 正しい → review "ok"、直した → "fixed"、足した → "added"、消した → 配列から消して removed を +1。
- 測定が 0 件の記事は measurements を空にして reviewed を true にする（「何も無い」も正解）。
- 位置は原文（sample.jsonl の body）の文字位置。text[span_start:span_end] が value_text と（空白・全半角・大小を寄せて）一致する。
雛形（gold.todo.jsonl）は draft から作り、review は "unchecked"・reviewed は false。check-gold は unchecked を通さない。
"""
from __future__ import annotations

import math
from pathlib import Path

from qnapnewshub import measure_quantity as mq
from qnapnewshub import measure_vocab as mv

from .common import read_jsonl, same_text, write_jsonl
from .draft import COND_KEYS

REVIEWS = ("ok", "fixed", "added")
CONTEXT = 70


def _ctx(body: str, a: int | None, b: int | None) -> str:
    if a is None or b is None:
        return "（位置なし: 原文で探す）"
    left = body[max(0, a - CONTEXT):a].replace("\n", " ⏎ ")
    right = body[b:b + CONTEXT].replace("\n", " ⏎ ")
    return f"…{left}【{body[a:b]}】{right}…"


def _uncovered(body: str, covered: list[tuple[int, int]], limit: int = 40) -> list[tuple[int, int]]:
    """下書きが取っていない数（単位の有無を問わない）。取りこぼしを探す手がかり。measure_quantity の走査を使う。"""
    if len(mq.normalized(body)) != len(body):
        return []                         # NFKC で長さが変わる本文は位置がずれるので手がかりを出さない
    out = []
    for m in mq.scalar_tokens(body, allow_qualified=True):
        a, b = m.span()
        if any(x < b and a < y for x, y in covered):
            continue
        out.append((a, b))
        if len(out) >= limit:
            break
    return out


def todo_for(sample: dict, drafted: dict | None) -> dict:
    items = []
    for i, m in enumerate((drafted or {}).get("measurements", []), 1):
        items.append({
            "id": f"a{sample['article_id']}-{i}", **{k: m.get(k) for k in (
                "subject_text", "metric_id", "metric_text", "value", "value_text", "unit", "unit_text",
                "stat", "method", "scenario", "span_start", "span_end")},
            "conds": [{k: c.get(k) for k in ("key", "value_text", "span_start", "span_end")} for c in m.get("conds", [])],
            "review": "unchecked", "draft_span_ok": m.get("span_ok", False)})
    return {"article_id": sample["article_id"], "body_hash": sample["body_hash"], "reviewed": False,
            "removed": 0, "note": "", "measurements": items}


def build(sample_path, draft_path, out_dir) -> dict:
    samples = read_jsonl(sample_path)
    drafts = {r["article_id"]: r for r in read_jsonl(draft_path)}
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    lines = ["# 検証表（下書きを原文と照らす）", "",
             "各項目を原文と照らして、gold.todo.jsonl を直し（review を ok・fixed・added に、reviewed を true に）、gold.jsonl として保存する。",
             "消す項目は配列から外して removed を増やす。足す項目は review を added にする。形は `sheet.py` の docstring。", ""]
    todo = []
    bad = 0
    for s in samples:
        d = drafts.get(s["article_id"])
        todo.append(todo_for(s, d))
        lines += [f"## 記事 {s['article_id']}: {s['title']}", f"層: {s.get('stratum', '')}　本文 {len(s['body'])} 字", ""]
        if d is None or d.get("error"):
            lines += [f"下書きなし（{(d or {}).get('error') or '未実行'}）。原文だけを見て足す。", ""]
        if d and d.get("truncated"):
            lines += ["**注意: 本文が長く、下書きは先頭だけ見ている。後ろは全部自分で足す。**", ""]
        covered = []
        for i, m in enumerate((d or {}).get("measurements", []), 1):
            ok = m.get("span_ok")
            bad += not ok
            if m.get("span_start") is not None:
                covered.append((m["span_start"], m["span_end"]))
            lines.append(f"### {s['article_id']}-{i}　{'' if ok else '【位置が原文と合わない】'}{'（同じ語が複数）' if m.get('span_ambiguous') else ''}")
            lines.append(f"- 対象: {m.get('subject_text') or '（無し）'}　指標: {m.get('metric_id') or '（無し）'}（{m.get('metric_text', '')}）")
            lines.append(f"- 値: {m.get('value_text')} → {m.get('value')} {m.get('unit') or ''}　stat={m.get('stat')} method={m.get('method')} scenario={m.get('scenario')}")
            lines.append(f"- 原文: {_ctx(s['body'], m.get('span_start'), m.get('span_end'))}")
            for c in m.get("conds", []):
                lines.append(f"  - 条件 {c.get('key')} = {c.get('value_text')}{'' if c.get('span_ok') else '【位置が合わない】'}: "
                             f"{_ctx(s['body'], c.get('span_start'), c.get('span_end'))}")
            lines.append("")
        rest = _uncovered(s["body"], covered)
        if rest:
            lines.append(f"#### 下書きが取っていない数（取りこぼしの手がかり。測定でないものも多い）: {len(rest)} 件")
            for a, b in rest:
                lines.append(f"- {_ctx(s['body'], a, b)}")
            lines.append("")
    (out / "sheet.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_jsonl(out / "gold.todo.jsonl", todo)
    return {"articles": len(samples), "items": sum(len(t["measurements"]) for t in todo), "span_ng": bad}


def _grounded(body: str, a: object, b: object, text: str, *, contains: bool = False) -> bool:
    """span が原文の範囲内で text と（寄せた表記で）一致する。contains=True は「32K」と「32k context」のように span が text を含めばよい。"""
    if not isinstance(a, int) or not isinstance(b, int) or isinstance(a, bool) or not 0 <= a < b <= len(body):
        return False
    return mv.fold(text) in mv.fold(body[a:b]) if contains else same_text(body[a:b], text)


def check(sample_path, gold_path) -> list[str]:
    """gold の検証。問題の一覧（空なら合格）。"""
    bodies = {s["article_id"]: s for s in read_jsonl(sample_path)}
    problems: list[str] = []
    seen: set[int] = set()
    for rec in read_jsonl(gold_path):
        aid = rec.get("article_id")
        tag = f"記事 {aid}"
        s = bodies.get(aid)
        if s is None:
            problems.append(f"{tag}: sample に無い記事")
            continue
        if aid in seen:
            problems.append(f"{tag}: 重複")
        seen.add(aid)
        if rec.get("body_hash") != s["body_hash"]:
            problems.append(f"{tag}: body_hash が sample と違う（本文が変わった）")
        if rec.get("reviewed") is not True:
            problems.append(f"{tag}: reviewed が true でない（未確認）")
        body = s["body"]
        ids: set[str] = set()
        for m in rec.get("measurements") or []:
            mid = m.get("id") or "(id 無し)"
            where = f"{tag} {mid}"
            if mid in ids:
                problems.append(f"{where}: id が重複")
            ids.add(mid)
            if m.get("review") not in REVIEWS:
                problems.append(f"{where}: review が {REVIEWS} のどれでもない（{m.get('review')!r}）")
            if not m.get("metric_id"):
                problems.append(f"{where}: metric_id が空")
            v = m.get("value")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                problems.append(f"{where}: value が数でない")
            if not isinstance(m.get("unit"), str):
                problems.append(f"{where}: unit が文字列でない（単位なしは空文字）")
            if not m.get("value_text"):
                problems.append(f"{where}: value_text が空")
            elif not _grounded(body, m.get("span_start"), m.get("span_end"), m["value_text"]):
                problems.append(f"{where}: span が原文の value_text と合わない")
            for c in m.get("conds") or []:
                cw = f"{where} 条件 {c.get('key')}"
                if c.get("key") not in COND_KEYS:
                    problems.append(f"{cw}: key が語彙に無い")
                if not c.get("value_text"):
                    problems.append(f"{cw}: value_text が空")
                elif not _grounded(body, c.get("span_start"), c.get("span_end"), c["value_text"], contains=True):
                    problems.append(f"{cw}: span が原文と合わない（原文に無い条件は書かない）")
    for aid in bodies.keys() - seen:
        problems.append(f"記事 {aid}: gold に無い（全件を確かめる）")
    return problems
