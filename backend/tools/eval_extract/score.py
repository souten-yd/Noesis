"""記事ごとに DB の物・関係・主張と正解を突き合わせ、数える（外へ通信しない・LLM を呼ばない）。

物の突き合わせ: 正解の物ごとに、表記のキー（names.py）が 1 つでも同じ DB の物を探す（名前が一致する物を先に、次に記事数の多い物）。
  同じ正解の物に当たる DB の物が 2 つ以上あれば、最初の 1 つが一致・残りは「重複（名寄せ漏れ）」。
  一致しなかった DB の物の分類: 媒体名／断片（正解の表記の一部）／複合（正解の表記を含む）／一般語の疑い（ヒューリスティック）／
  正解に無い（原文に出る）／原文に出ない。「正解に無い」には、正解の注釈が主題の物だけを拾っているため本当は正しい物も混ざる（精度の下限）。
関係の突き合わせ: DB の関係の両端を、上の対応で正解の物へ写す。両端が正解の物なら、正解の関係と比べる。
  一致（述語も向きも同じ。competes・contradicts は向きなし）／向き違い／述語違い（同じ 2 物の別の述語）／正解に無い関係／
  端が正解の物でない（物の誤りに由来）。重複する DB の関係は「重複」。
主張: 正解の主張に数字があれば、同じ記事の DB の主張の文・値に、その数字の半分以上が出るかで再現率だけを測る（精度は測らない: 正解の主張は 0〜3 件の抜粋）。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from qnapnewshub import extract
from qnapnewshub.kg import SYMMETRIC

from . import names

ARTICLE_BUCKETS = ((1, 1, "1"), (2, 4, "2〜4"), (5, 19, "5〜19"), (20, 10**9, "20 以上"))
CONF_THRESHOLDS = (0.0, 0.3, 0.5, 0.7, 0.8, 0.9)


def bucket_of(n: int) -> str:
    for lo, hi, label in ARTICLE_BUCKETS:
        if lo <= n <= hi:
            return label
    return "1"


def _gkeys(g: dict) -> set[str]:
    return names.surface_keys([g["name"], *g.get("aliases", [])])


def match_entities(gold_entities: list[dict], db_entities: list[dict], media: set[str], text_key: str) -> dict:
    """物の突き合わせ。戻り: matches[(gold 添字, db 添字)]・dups・unmatched（分類つき）・db2gold（重複も含む db の id → gold 添字）。"""
    gk = [_gkeys(g) for g in gold_entities]
    all_gold = set().union(*gk) if gk else set()
    taken: dict[int, int] = {}          # gold 添字 -> db 添字
    for gi, g in enumerate(gold_entities):
        cands = [di for di, d in enumerate(db_entities) if di not in taken.values() and names.same_thing(d["keys"], gk[gi])]
        if not cands:
            continue
        cands.sort(key=lambda di: (not (db_entities[di]["own_keys"] & gk[gi]), -db_entities[di]["article_count"], di))
        taken[gi] = cands[0]
    matched_db = {di: gi for gi, di in taken.items()}
    dups: list[int] = []
    unmatched: list[tuple[int, str]] = []
    db2gold = {db_entities[di]["id"]: gi for di, gi in matched_db.items()}
    for di, d in enumerate(db_entities):
        if di in matched_db:
            continue
        hit = next((gi for gi in range(len(gold_entities)) if names.same_thing(d["keys"], gk[gi])), None)
        if hit is not None:
            dups.append(di)
            db2gold[d["id"]] = hit
            continue
        unmatched.append((di, classify_unmatched(d, all_gold, media, text_key)))
    return {"taken": taken, "dups": dups, "unmatched": unmatched, "db2gold": db2gold}


def classify_unmatched(d: dict, all_gold_keys: set[str], media: set[str], text_key: str) -> str:
    if d["own_keys"] & media:
        return "媒体名"
    for k in sorted(d["own_keys"], key=len, reverse=True):
        rel = names.relation_of_keys(k, all_gold_keys)
        if rel == "fragment":
            return "断片"
        if rel == "compound":
            return "複合"
    if names.looks_generic(d["name"]):
        return "一般語の疑い"
    if any(k in text_key for k in d["own_keys"]):
        return "正解に無い（原文に出る）"
    return "原文に出ない"


def _rel_class(s: int | None, o: int | None, pred: str, gold_rel: dict) -> str:
    if s is None or o is None:
        return "端が正解の物でない"
    sym = pred in SYMMETRIC
    if (s, pred, o) in gold_rel or (sym and (o, pred, s) in gold_rel):
        return "一致"
    if not sym and (o, pred, s) in gold_rel:
        return "向き違い"
    if any({a, b} == {s, o} for (a, _p, b) in gold_rel):
        return "述語違い"
    return "正解に無い関係"


def score_article(doc: dict, head: dict, db: dict, media: set[str]) -> dict:
    gold_e, gold_r = doc["entities"], doc["relations"]
    text_key = names.key(f"{head['title']} {head['summary']} {head['body']}")
    input_key = names.key(f"{head['title']} {head['summary']}")
    m = match_entities(gold_e, db["entities"], media, text_key)
    taken = m["taken"]
    gindex = {g["name"]: i for i, g in enumerate(gold_e)}
    gold_rel = {(gindex[r["subject"]], r["predicate"], gindex[r["object"]]) for r in gold_r}
    ents = []
    for di, d in enumerate(db["entities"]):
        gi = next((g for g, x in taken.items() if x == di), None)
        if gi is not None:
            cls = "一致"
        elif di in m["dups"]:
            cls = "重複（名寄せ漏れ）"
        else:
            cls = dict(m["unmatched"])[di]
        ents.append({"name": d["name"], "type": d["type"], "article_count": d["article_count"], "class": cls,
                     "gold": gold_e[gi]["name"] if gi is not None else "",
                     "type_ok": (gi is not None and d["type"] == gold_e[gi]["type"]), "gold_type": gold_e[gi]["type"] if gi is not None else ""})
    reach = [any(k in input_key for k in _gkeys(g)) for g in gold_e]
    gold_hit = [gi in taken for gi in range(len(gold_e))]
    # 関係
    rels, seen_ids, seen_gold = [], set(), set()
    for r in db["relations"]:
        if r["id"] in seen_ids:
            continue
        seen_ids.add(r["id"])
        s, o = m["db2gold"].get(r["s"]), m["db2gold"].get(r["o"])
        cls = _rel_class(s, o, r["type"], gold_rel)
        triple = (s, r["type"], o) if r["type"] not in SYMMETRIC or (s or 0) <= (o or 0) else (o, r["type"], s)
        if cls == "一致":
            if triple in seen_gold:
                cls = "重複"
            seen_gold.add(triple)
        rels.append({"id": r["id"], "type": r["type"], "conf": r["conf"], "status": r["status"], "tier": r["tier"], "grounded": r["grounded"],
                     "ev_conf": r["ev_conf"], "class": cls, "s": s, "o": o, "triple": triple})
    gold_rel_hit = set()
    for r in rels:
        if r["class"] == "一致":
            gold_rel_hit.add(r["triple"])
    pair_hit = {frozenset((r["s"], r["o"])) for r in rels if r["class"] in ("一致", "向き違い", "述語違い", "重複")}
    grel = []
    for (s, p, o) in sorted(gold_rel):
        t = (s, p, o) if p not in SYMMETRIC or s <= o else (o, p, s)
        grel.append({"type": p, "hit": t in gold_rel_hit or (s, p, o) in gold_rel_hit, "pair_hit": frozenset((s, o)) in pair_hit,
                     "ends_found": s in taken and o in taken})
    # 主張（再現率だけ）
    claims_total = claims_hit = 0
    dbnums = [extract.numbers_in(f"{c['text']} {c['value']}") for c in db["claims"]]
    for c in doc["claims"]:
        want = extract.numbers_in(c["text"])
        if not want:
            continue
        claims_total += 1
        if any(len(want & d) / len(want) >= 0.5 and want & d for d in dbnums):
            claims_hit += 1
    return {"id": doc["article_id"], "title": doc["title"], "lang": doc.get("lang", ""), "extract_v": head["extract_v"],
            "gold_n": len(gold_e), "gold_hit": gold_hit, "gold_reach": reach, "gold_types": [g["type"] for g in gold_e],
            "gold_names": [g["name"] for g in gold_e], "ents": ents, "rels": rels, "grel": grel,
            "claims_total": claims_total, "claims_hit": claims_hit, "db_claims": len(db["claims"]), "gold_claims": len(doc["claims"])}


def prf(tp: int, n_pred: int, n_gold: int) -> tuple[float, float, float]:
    p = tp / n_pred if n_pred else 0.0
    r = tp / n_gold if n_gold else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def summarize(arts: list[dict]) -> dict:
    out: dict = {"articles": len(arts)}
    e_tp = sum(1 for a in arts for e in a["ents"] if e["class"] == "一致")
    e_db = sum(len(a["ents"]) for a in arts)
    e_gold = sum(a["gold_n"] for a in arts)
    out["entity"] = dict(zip(("p", "r", "f1"), prf(e_tp, e_db, e_gold))) | {"tp": e_tp, "db": e_db, "gold": e_gold}
    reach_gold = sum(1 for a in arts for x in a["gold_reach"] if x)
    reach_hit = sum(1 for a in arts for h, x in zip(a["gold_hit"], a["gold_reach"]) if h and x)
    out["entity_reach"] = {"gold": reach_gold, "hit": reach_hit, "r": reach_hit / reach_gold if reach_gold else 0.0}
    out["entity_classes"] = Counter(e["class"] for a in arts for e in a["ents"])
    pairs = [e for a in arts for e in a["ents"] if e["class"] == "一致"]
    out["type"] = {"n": len(pairs), "ok": sum(1 for e in pairs if e["type_ok"]), "db_other": sum(1 for e in pairs if e["type"] == "other"),
                   "confusion": Counter((e["gold_type"], e["type"]) for e in pairs if not e["type_ok"])}
    by_type = defaultdict(lambda: [0, 0])      # 正解の種類ごとの再現
    for a in arts:
        for t, h in zip(a["gold_types"], a["gold_hit"]):
            by_type[t][0] += 1
            by_type[t][1] += int(h)
    out["recall_by_type"] = {k: tuple(v) for k, v in sorted(by_type.items())}
    buckets: dict = {}
    for _lo, _hi, label in ARTICLE_BUCKETS:
        es = [e for a in arts for e in a["ents"] if bucket_of(e["article_count"]) == label]
        buckets[label] = {"n": len(es), "tp": sum(1 for e in es if e["class"] == "一致"), "classes": Counter(e["class"] for e in es if e["class"] != "一致"),
                          "type_ok": sum(1 for e in es if e["class"] == "一致" and e["type_ok"])}
    out["entity_buckets"] = buckets
    rels = [r for a in arts for r in a["rels"]]
    grel = [g for a in arts for g in a["grel"]]
    n_tp = sum(1 for r in rels if r["class"] == "一致")
    out["relation"] = dict(zip(("p", "r", "f1"), prf(n_tp, len(rels), len(grel)))) | {"tp": n_tp, "db": len(rels), "gold": len(grel)}
    out["relation_classes"] = Counter(r["class"] for r in rels)
    both = [r for r in rels if r["class"] in ("一致", "向き違い", "述語違い", "正解に無い関係", "重複")]
    out["relation_both_ends"] = {"n": len(both), "tp": n_tp, "p": n_tp / len(both) if both else 0.0}
    loose_tp = sum(1 for r in rels if r["class"] in ("一致", "向き違い", "述語違い"))
    out["relation_pair"] = {"p": loose_tp / len(rels) if rels else 0.0, "r": sum(1 for g in grel if g["pair_hit"]) / len(grel) if grel else 0.0}
    found = [g for g in grel if g["ends_found"]]
    out["relation_recall_given_ends"] = {"n": len(found), "hit": sum(1 for g in found if g["hit"]),
                                         "r": sum(1 for g in found if g["hit"]) / len(found) if found else 0.0}
    out["relation_ungrounded"] = {"n": sum(1 for r in rels if r["tier"] == "none"), "of": len(rels)}
    by_pred: dict = {}
    for p in sorted({r["type"] for r in rels} | {g["type"] for g in grel}):
        rs = [r for r in rels if r["type"] == p]
        gs = [g for g in grel if g["type"] == p]
        by_pred[p] = {"db": len(rs), "tp": sum(1 for r in rs if r["class"] == "一致"), "gold": len(gs), "gold_hit": sum(1 for g in gs if g["hit"])}
    out["relation_by_pred"] = by_pred
    conf_table = []
    for t in CONF_THRESHOLDS:
        sel = [r for r in rels if r["conf"] >= t]
        tp = sum(1 for r in sel if r["class"] == "一致")
        conf_table.append({"t": t, "n": len(sel), "tp": tp, "p": tp / len(sel) if sel else 0.0, "r": tp / len(grel) if grel else 0.0})
    out["conf_table"] = conf_table
    out["conf_values"] = sorted({round(r["conf"], 3) for r in rels})
    tier_table = []
    for label, ok in (("exact のみ", {"exact"}), ("exact＋paraphrase", {"exact", "paraphrase"}), ("すべて（none を含む）", {"exact", "paraphrase", "none"})):
        sel = [r for r in rels if r["tier"] in ok]
        tp = sum(1 for r in sel if r["class"] == "一致")
        tier_table.append({"label": label, "n": len(sel), "tp": tp, "p": tp / len(sel) if sel else 0.0, "r": tp / len(grel) if grel else 0.0})
    out["tier_table"] = tier_table
    ct = sum(a["claims_total"] for a in arts)
    out["claims"] = {"gold_with_numbers": ct, "hit": sum(a["claims_hit"] for a in arts), "r": (sum(a["claims_hit"] for a in arts) / ct if ct else 0.0),
                     "gold": sum(a["gold_claims"] for a in arts), "db": sum(a["db_claims"] for a in arts)}
    return out
