"""flow: 取り込みの流れで今動いている部品（numeric・bench。LLM の返事を保存した claims と、規則の部分）を gold と同じ指標で測る（MEASUREMENT 5.2）。

比べる対象（どれも LLM は呼ばない・外へ通信しない・DB は mode=ro）:
  A. measure_extract.analyze（規則・main にあるが流れにつながっていない）
  B. 流れの出力 = 評価用の DB の写しにある claims（extract・numeric の LLM の返事を、実際の取り込みの流れが保存したもの）。
     measure_extract の出力と同じ形へ写す小さな変換（`claims_to_measurements`）:
       1. 値と単位: bench.parse_value(claim.value, claim.text)。数として読めない値（日付・範囲・文字列）は、/metrics/compare も読めないので除く。
       2. 位置: claims は原文の位置を持たない。claim.text 末尾の（…）を引用とみなし、本文へ揃えて（measure_extract.align）、その範囲の中で値と同じ数の出現を探す。
          引用が揃わなければ本文全体で同じ数の最初の出現。見つからない主張は位置なし（採点で対応づかない＝余計に数える）。
       3. 条件: bench.cond_of(claim.cond, claim.text, kind=...)（読む側 `/metrics/compare` と同じ関数）。条件の位置は、本文の中でその値が字句どおり出る所のうち数値に一番近いもの。
          本文のどこにも出ない条件は位置なし（「原文に無い条件」に数える）。
       4. 指標: bench.metric_id(kind, text, unit)。
       5. 同じ位置・値・単位の主張が複数あれば 1 つにまとめる（`dedupe=True`・既定）。numeric と extract が同じ数を二重に書いたぶんを余計に数えないため。
  C. bench.parse_cond だけ（数値は gold のものを使う）: gold の各測定の数値を含む文に parse_cond を当てた条件を、gold の条件と比べる。条件の規則だけの力を、数値の取りこぼしと切り離して見る。
  D. numeric の候補の文（candidate_windows・LLM に渡す前の規則）に、gold の数値が入っている割合 = numeric の再現率の上限。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from noesis import bench, numeric
from noesis import measure_extract as mx
from noesis import measure_quantity as mq
from noesis import measure_vocab as mv

from . import score as sc
from .common import read_jsonl

_QUOTE = re.compile(r"（([^（）]+(?:（[^（）]*）[^（）]*)*)）\s*$")


def _tokens(body: str):
    for m in mq.TOKEN.finditer(body):
        try:
            yield m.start(), m.end(), mq.decimal_value(m.group())
        except ValueError:
            continue


def _locate_cond(body: str, value: str, near: int) -> tuple[int, int] | None:
    best = None
    hint = 0
    while True:
        sp = mx.align(body, value, hint)
        if sp is None:
            break
        if best is None or abs(sp[0] - near) < abs(best[0] - near):
            best = sp
        hint = sp[0] + 1
    return best


def load_claims(db_path: str | Path, ids: list[int]) -> dict[int, list[dict]]:
    con = sqlite3.connect(f"file:{Path(db_path).expanduser()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out: dict[int, list[dict]] = {i: [] for i in ids}
    q = ",".join(str(int(i)) for i in ids)
    for r in con.execute(f"select id, article_id, kind, text, value, cond, prompt_version from claims where article_id in ({q}) and value != '' order by id"):
        out[r["article_id"]].append(dict(r))
    con.close()
    return out


def claims_to_measurements(body: str, claims: list[dict], *, dedupe: bool = True, versions: set[str] | None = None, lenient: bool = False) -> tuple[list[dict], dict]:
    toks = list(_tokens(body))
    out: list[dict] = []
    stat = {"claims": 0, "unreadable": 0, "unlocated": 0}
    seen: set[tuple] = set()
    for c in claims:
        if versions is not None and c["prompt_version"] not in versions:
            continue
        stat["claims"] += 1
        num, unit = bench.parse_value(c["value"], c["text"])
        if num is None and lenient:      # 読む側が拒む値（4.8 Gbps・151 mm・3万円）も、先頭の数と残りの文字列を単位として救う（抽出の質と読み側の単位の限界を分ける）
            sm = next(iter(mq.scalar_tokens(mq.normalized(c["value"]))), None)
            if sm is not None:
                num, unit = float(mq.decimal_value(sm.group())), mq.normalized(c["value"])[sm.end():].strip()
        if num is None:
            stat["unreadable"] += 1
            continue
        m = _QUOTE.search(c["text"])
        rng = mx.align(body, m.group(1)) if m else None
        cand = [(s, e) for s, e, v in toks if float(v) == num]
        pick = None
        if rng:
            pick = next(((s, e) for s, e in cand if rng[0] <= s and e <= rng[1]), None)
        if pick is None:
            pick = cand[0] if cand else None
        if pick is None:
            stat["unlocated"] += 1
            out.append({"value": num, "value_text": c["value"], "unit": unit, "span_start": None, "span_end": None, "conds": [],
                        "metric_id": bench.metric_id(c["kind"], c["text"], unit)})
            continue
        key = (pick, num, unit)
        if dedupe and key in seen:
            continue
        seen.add(key)
        conds = []
        for k, v in bench.cond_of(c["cond"], c["text"], kind=c["kind"]).items():
            sp = _locate_cond(body, v, pick[0])
            conds.append({"key": k, "value_text": v, "span_start": sp[0] if sp else None, "span_end": sp[1] if sp else None})
        out.append({"value": num, "value_text": c["value"], "unit": unit, "span_start": pick[0], "span_end": pick[1], "conds": conds,
                    "metric_id": bench.metric_id(c["kind"], c["text"], unit)})
    return out, stat


def _sentence_of(body: str, start: int) -> tuple[int, str]:
    a = max(body.rfind("\n", 0, start), body.rfind("。", 0, start), body.rfind(". ", 0, start))
    a = a + 1 if a >= 0 else 0
    ends = [i for i in (body.find("\n", start), body.find("。", start), body.find(". ", start)) if i >= 0]
    b = min(ends) + 1 if ends else len(body)
    return a, body[a:b]


def parse_cond_on_gold(body: str, gold: list[dict]) -> list[dict]:
    """C: gold の数値はそのまま、条件だけ bench.parse_cond（数値を含む文）に置き換える。指標は gold のものを渡す（条件だけを見る）。"""
    out = []
    for g in gold:
        a, sent = _sentence_of(body, g["span_start"])
        conds = []
        for k, v in bench.parse_cond(sent).items():
            sp = mx.align(sent, v)
            conds.append({"key": k, "value_text": v, "span_start": a + sp[0] if sp else None, "span_end": a + sp[1] if sp else None})
        out.append({**g, "conds": conds})
    return out


def window_coverage(body: str, gold: list[dict]) -> tuple[int, int, float]:
    t0 = time.perf_counter()
    wins = numeric.candidate_windows(body)
    sec = time.perf_counter() - t0
    blob = mv.fold(" ".join(" ".join(w["units"]) for w in wins))
    hit = sum(1 for g in gold if mv.fold(g.get("value_text") or "") and mv.fold(g["value_text"]) in blob)
    return hit, len(gold), sec


def run(sample_path, gold_path, split_path, db_path, out_json, out_md) -> dict:
    samples = {s["article_id"]: s for s in read_jsonl(sample_path)}
    gold_all = read_jsonl(gold_path)
    split = json.loads(Path(split_path).read_text(encoding="utf-8"))
    claims = load_claims(db_path, list(samples))
    by_body = {s["body"]: i for i, s in samples.items()}
    result: dict = {}
    for name, ids in (("調整用", split["tune"]), ("最終用", split["final"]), ("全部", split["tune"] + split["final"])):
        gold = [g for g in gold_all if g["article_id"] in set(ids)]
        sub = {i: samples[i] for i in ids}
        res: dict = {}
        res["A measure_extract.analyze"] = sc.score(sub, gold, mx.analyze)
        for label, versions, dedupe, *rest in (("B 流れの claims（全部・重複まとめ）", None, True), ("B' 流れの claims（重複まとめず）", None, False),
                                         ("B+ 流れの claims（読めない単位も救う）", None, True, True),
                                         ("B'' numeric の claims だけ（num*）", {"num1", "num3"}, True, False)):
            stats = {"claims": 0, "unreadable": 0, "unlocated": 0}

            def fa(body, versions=versions, dedupe=dedupe, stats=stats, lenient=bool(rest and rest[0])):
                ms, st = claims_to_measurements(body, claims[by_body[body]], dedupe=dedupe, versions=versions, lenient=lenient)
                for k in stats:
                    stats[k] += st[k]
                return {"measurements": ms}
            r = sc.score(sub, gold, fa)
            r["adapter"] = stats
            res[label] = r
        gmap = {g["article_id"]: g for g in gold}
        res["C bench.parse_cond だけ（数値は gold）"] = sc.score(
            sub, gold, lambda body: {"measurements": parse_cond_on_gold(body, gmap[by_body[body]]["measurements"])})
        hit = tot = 0
        sec = 0.0
        for g in gold:
            h, t, s = window_coverage(samples[g["article_id"]]["body"], g["measurements"])
            hit += h
            tot += t
            sec += s
        res["D numeric の候補の文に gold が入る割合"] = {"hit": hit, "gold": tot, "ratio": round(hit / tot, 4) if tot else None, "cpu_seconds": round(sec, 3)}
        res["articles"] = len(gold)
        result[name] = res
    Path(out_json).expanduser().write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    Path(out_md).expanduser().write_text(table(result), encoding="utf-8")
    return result


def table(result: dict) -> str:
    out = []
    for name, res in result.items():
        out += [f"## {name}（{res['articles']} 記事）", "", "| 構成 | 取り出し | P | R | 条件P | 条件R | 結び付け | 結び付け（条件のみ） | 指標一致 | 誤統合 | 原文に無い条件 | CPU 秒 |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for k, r in res.items():
            if not k[0] in "ABC" or not isinstance(r, dict):
                continue
            f = sc._fmt
            out.append(f"| {k} | {r['extracted_measurements']} | {f(r['number_precision'])} | {f(r['number_recall'])} | {f(r['cond_precision'])} | {f(r['cond_recall'])} | "
                       f"{f(r['binding_accuracy'])} | {f(r['binding_conds_only'])} | {f(r['metric_agree'])} | {r['merge_errors']} | {r['ungrounded_conds']} | {r['analyze_seconds']} |")
        d = [v for k, v in res.items() if k.startswith("D")][0]
        out += ["", f"D numeric の候補の文に gold が入る割合: {d['hit']}/{d['gold']} = {d['ratio']}（候補の選び出し CPU {d['cpu_seconds']} 秒）", ""]
        for k, r in res.items():
            if isinstance(r, dict) and "adapter" in r:
                out.append(f"- {k} の変換: {r['adapter']}")
        out.append("")
    return "\n".join(out)
