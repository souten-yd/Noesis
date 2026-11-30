"""保存した LLM の返事を、本番と同じ検査・後処理に通して正解と照らす（`./hub.sh eval-extract --replies <raw の json>...`）。

LLM を呼ばない・鍵を読まない・通信しない。DB は読み取り専用（mode=ro）で、読むのは記事の題・取得元・媒体名の一覧・実在する組織の名前だけ。DB へは書かない。
入力の形: {provider, model, parallel, batch, wall_seconds, mode（"full" なら全部入りの指示。無ければ取り出しだけ）, parts: [{ids, seconds, error, raw, source_texts}]}。
流れ: llm.reply_text → prep.parse（本番の検査そのまま）→ 記憶の中で後処理（entities.apply_extractions と同じ順: thing_name.clean_name → thing_filter.reject →
  関係の相手の解決 → rel_quality.rewrite・member_ok → rel_quality.summary_for_new の確かさ）→ score.score_article（既存の物差し）。「前」は後処理なし（確かさは従来の kg.TIER_CONF）。
後処理の未適用（DB の横断が要るもの）: 名寄せ（entity_merge）・複合名の分割（thing_name.split_parts）・括弧の別名の名寄せ・夜の掃除での記事数つきの判定（shape_reason の article_count）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

from qnapnewshub import entities as ent_mod
from qnapnewshub import extract, kg, llm, prep, rel_quality, thing_filter, thing_name
from qnapnewshub.extract import normalize_key
from qnapnewshub.kg import SYMMETRIC

from . import dbread, gold, names, score

MIN_CONF = kg.REL_SHOW_MIN
STAGE_THING, STAGE_PLATFORM, STAGE_LIMIT, STAGE_TYPES, STAGE_DUP, STAGE_CONF = (
    "端が物の除外（一般語・取得元・役職・媒体）", "端がプラットフォーム", "端が物の上限で入らない", "型の組み合わせ（relation_ok）", "重複（同じ関係へ合流）", "確かさが閾値未満（文脈に出さない）")
NOT_APPLIED = ("名寄せ（entity_merge。記事をまたぐ）", "複合名の分割（thing_name.split_parts。DB に実在する物が要る）", "括弧の別名の名寄せ（paren_alias）",
               "記事数つきの一般語判定（shape_reason の article_count。物の除外では本番の登録時と同じく未指定）", "同じ物の記事をまたぐ型の格上げ")
_JA = re.compile(r"[぀-ヿ一-鿿]")


def load_raw(path: Path) -> dict:
    d = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if not isinstance(d.get("parts"), list):
        raise gold.GoldError(f"{path}: parts がありません")
    d.setdefault("mode", "extract")
    return d


def read_parts(raw: dict) -> dict:
    """返事を本番の検査に通す。戻り: {"got": {記事 id: parse の項目}, "ids": 全記事 id, "failed": 失敗した塊, "broken": JSON が壊れた塊, "sources": {id: 原文}}。"""
    full = raw.get("mode") == "full"
    got: dict[int, dict] = {}
    ids: list[int] = []
    sources: dict[int, str] = {}
    failed = broken = 0
    for part in raw["parts"]:
        pids = [int(i) for i in part["ids"]]
        ids += [i for i in pids if i not in ids]      # やり直しの塊（strict）は同じ記事を含むので、記事は 1 回だけ数える
        srcs = list(part.get("source_texts") or [])
        sources.update({i: s for i, s in zip(pids, srcs)})
        if part.get("error") or not part.get("raw"):
            failed += 1
            continue
        try:
            text = llm.reply_text(raw.get("provider", ""), raw.get("model", ""), part["raw"])
        except llm.LlmUnavailable:
            failed += 1
            continue
        try:
            parsed = prep.parse(text, len(pids), srcs, extract_only=not full, relation_heavy=bool(raw.get("relation_heavy")))      # relation_heavy: 関係の判定を通した返事（other を許し・8 本まで）
        except ValueError:      # json.JSONDecodeError も含む
            broken += 1
            continue
        for n, item in parsed.items():
            if raw.get("verified") and item.get("extract"):
                for r in item["extract"]["relations"]:
                    r["verdict"] = "yes"      # verified: 返事の関係はすべて全文の判定で yes（analysis.py の③。partial・no は返事から除いてある）
            got[pids[n - 1]] = item      # やり直しの塊は後に並ぶので、合格しなかった記事の答えを上書きする（本番の _run_batches と同じ）
    return {"got": got, "ids": ids, "failed": failed, "broken": broken, "sources": sources}


class _Ents:
    """1 記事の物の集まり（entities.apply_extractions の linked・by_name の記憶版）。"""

    def __init__(self) -> None:
        self.cache: dict[str, dict] = {}
        self.linked: dict[str, dict] = {}
        self.by_name: dict[str, dict] = {}

    def get(self, name: str, kind: str) -> dict | None:
        key = normalize_key(name)
        if not key:
            return None
        e = self.cache.get(key)
        if e is None:
            e = self.cache[key] = {"key": key, "name": name[:200], "type": kind if kind in extract.ENTITY_TYPES else "other"}
        elif e["type"] == "other" and kind in extract.ENTITY_TYPES and kind != "other":
            e["type"] = kind
        return e

    def link(self, e: dict | None) -> None:
        if e is not None and e["key"] not in self.linked and len(self.linked) < ent_mod.MAX_ENTITIES_PER_ARTICLE:
            self.linked[e["key"]] = e


def apply_in_memory(data: dict, source: str, title: str, org_keys: frozenset, post: bool) -> dict:
    """parse の extract（entities・facts・relations）を、DB へ書かずに本番の登録と同じ順で当てる。戻り: {"entities","relations","claims"}（score の入力の形の前の形）。"""
    E = _Ents()

    def excluded(name: str, kind: str = "other") -> bool:
        return bool(post and thing_filter.reject(name, kind, source=source, title=title))

    for row in data.get("entities", []):
        name = thing_name.clean_name(row["name"], org_keys) if post else row["name"]
        if excluded(name, row["type"]):
            continue
        e = E.get(name, row["type"])
        if e is not None:
            E.by_name[normalize_key(row["name"])] = e
            E.by_name[normalize_key(name)] = e
            E.link(e)
    claims = []
    for fact in data.get("facts", []):
        key = normalize_key(fact["about"])
        why = thing_filter.reject(fact["about"], "other", source=source, title=title) if post else ""
        if why == "spec" and E.linked:
            key = next(iter(E.linked))
        elif why:
            continue
        e = E.by_name.get(key) or E.linked.get(key)
        if e is None and len(E.linked) < ent_mod.MAX_ENTITIES_PER_ARTICLE:
            e = E.get(fact["about"], "other")
            E.link(e)
            if e is not None:
                E.by_name[key] = e
        claims.append({"kind": fact["kind"], "text": fact["text"], "value": fact.get("value", ""), "entity_id": None})
    work = []
    fates: dict[int, str] = {}      # 元の返事の関係（添字）→ 捨てられた段（残ったものは入らない）。stages() が数える
    for raw_i, rel in enumerate(data.get("relations", [])):
        ends = []
        gone = ""
        for name in (rel["subject"], rel["object"]):
            if excluded(name):
                ends.append(None)
                gone = gone or STAGE_THING
                continue
            if post and thing_filter.is_platform(name) and rel["type"] != "other":
                ends.append(None)
                gone = gone or STAGE_PLATFORM
                continue
            e = E.by_name.get(normalize_key(name)) or E.linked.get(normalize_key(name))
            if e is None and len(E.linked) < ent_mod.MAX_ENTITIES_PER_ARTICLE:
                e = E.get(name, "other")
                E.link(e)
                if e is not None:
                    E.by_name[normalize_key(name)] = e
            ends.append(e)
        if not all(ends):
            fates[raw_i] = gone or STAGE_LIMIT
            continue
        was = rel["type"]
        if post:
            new_type, swap = rel_quality.rewrite(rel["type"], ends[0]["type"], ends[1]["type"], rel.get("quote", ""))
            if swap:
                ends = [ends[1], ends[0]]
            if new_type != rel["type"]:
                rel = {**rel, "type": new_type}
        ok = extract.relation_ok(rel["type"], ends[0]["type"], ends[1]["type"])
        if ok or (post and rel_quality.member_ok(rel["type"], ends[0]["type"], ends[1]["type"], rel.get("quote", ""))):
            work.append((rel, ends[0], ends[1], raw_i, rel["type"] if rel["type"] != was else ""))
        else:
            fates[raw_i] = STAGE_TYPES
    rels: dict[tuple, dict] = {}
    for rel, s, o, raw_i, rewritten in work:
        tier = str(rel.get("tier") or "") or ("exact" if rel.get("grounded") else "none")
        if post:
            conf = rel_quality.summary_for_new(rel["type"], rel_quality.End(s["name"], s["type"], (), 1), rel_quality.End(o["name"], o["type"], (), 1), rel.get("quote", ""), title, tier, str(rel.get("verdict") or ""))
        else:
            conf = kg.TIER_CONF.get(tier, kg.TIER_CONF["none"])
        k = (s["key"], rel["type"], o["key"]) if rel["type"] not in SYMMETRIC or s["key"] <= o["key"] else (o["key"], rel["type"], s["key"])
        if k not in rels or conf > rels[k]["conf"]:
            if k in rels:
                fates[rels[k]["raw"]] = STAGE_DUP
            rels[k] = {"s": s["key"], "o": o["key"], "type": rel["type"], "conf": conf, "status": "", "evidence_count": 1, "tier": tier,
                       "grounded": tier == "exact", "ev_conf": conf, "raw": raw_i, "rewritten": rewritten}
        else:
            fates[raw_i] = STAGE_DUP
    ents = [{"id": e["key"], "name": e["name"], "type": e["type"], "article_count": 1,
             "keys": names.surface_keys([e["name"]]), "own_keys": names.variants(e["name"])} for e in E.linked.values()]
    return {"entities": ents, "relations": list(rels.values()), "claims": claims, "fates": fates}


def _db_inputs(db: Path) -> tuple[dict[int, dict], set[str], frozenset]:
    conn = dbread.open_ro(db)
    try:
        heads = {r["id"]: {"id": r["id"], "title": r["title"] or "", "source": r["source"] or ""} for r in conn.execute("SELECT id, title, source FROM news_items")}
        media = dbread.media_keys(conn)
    finally:
        conn.close()
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    eng = create_engine(f"sqlite:///file:{db}?mode=ro&uri=true")
    try:
        with Session(eng) as s:
            org = thing_name.known_org_keys(s)
    finally:
        eng.dispose()
    return heads, media, org


def _classify(doc: dict, head: dict, mem: dict, media: set) -> tuple[dict, dict]:
    """1 記事の（記憶の中の）抽出を採点用の形にして score_article に通す。戻り: (記事の採点, {元の返事の関係の添字: (採点の分類, 述語, 確かさ)})（確かさが閾値未満の関係も含む）。"""
    for i, r in enumerate(mem["relations"]):
        r["id"] = i
    eid = {e["id"]: n for n, e in enumerate(mem["entities"])}
    for r in mem["relations"]:
        r["s"], r["o"] = eid.get(r["s"], r["s"]), eid.get(r["o"], r["o"])
    for n, e in enumerate(mem["entities"]):
        e["id"] = n
    shown = {**mem, "relations": [r for r in mem["relations"] if r["conf"] >= MIN_CONF]}
    art = score.score_article(doc, head, shown, media)
    by_id = {r["id"]: r["class"] for r in art["rels"]}
    return art, {r["raw"]: (by_id.get(r["id"], ""), r["type"], r["conf"], r["rewritten"]) for r in mem["relations"] if "raw" in r}


def _inputs(doc: dict, parsed: dict, heads: dict) -> tuple[dict, dict | None, str]:
    aid = int(doc["article_id"])
    h = heads.get(aid)
    if h is None:
        raise gold.GoldError(f"記事 {aid} が DB にありません")
    head = {"id": aid, "title": h["title"], "summary": parsed["sources"].get(aid, ""), "source": h["source"], "extract_v": "", "body": ""}
    return head, ((parsed["got"].get(aid) or {}).get("extract")), h["source"]


def _score(docs: list[dict], parsed: dict, heads: dict, media: set, org: frozenset, post: bool) -> list[dict]:
    arts = []
    for doc in docs:
        head, data, source = _inputs(doc, parsed, heads)
        mem = apply_in_memory(data, source, head["title"], org, post) if data else {"entities": [], "relations": [], "claims": []}
        arts.append(_classify(doc, head, mem, media)[0])
    return arts


def stages(docs: list[dict], parsed: dict, heads: dict, media: set, org: frozenset) -> dict:
    """後処理の段ごとの内訳。元の返事の関係 1 本ずつを「前」（後処理なし）と「後」で採点し、段ごとに数える。
    戻り: {"before_tp", "after_tp", "stages": {段: {"n"（その段で捨てた本数）, "tp_lost"（前で一致だったのに捨てた）, "fp_removed"（前で一致でなかったものを捨てた）}},
           "rewrites": [{"from", "to", "before"（前の分類）, "after"（後の分類）, "n"}]}。「前」で出ていない関係（型の規則・確かさで既に落ちた）は数えない。"""
    st: dict[str, dict] = {}
    rw: dict[tuple, int] = {}
    tp_b = tp_a = 0
    for doc in docs:
        head, data, source = _inputs(doc, parsed, heads)
        if not data:
            continue
        res = {}
        for post in (False, True):
            mem = apply_in_memory(data, source, head["title"], org, post)
            res[post] = (_classify(doc, head, mem, media)[1], mem["fates"])
        before, after = res[False][0], res[True][0]
        tp_b += sum(1 for c in before.values() if c[0] == "一致")
        tp_a += sum(1 for c in after.values() if c[0] == "一致")
        for i, raw_rel in enumerate(data["relations"]):
            b, a = before.get(i), after.get(i)
            if b is None or not b[0]:
                continue      # 「前」で出ていない
            if a is not None and a[3]:
                key = (raw_rel["type"], a[1], b[0], a[0] or "（確かさで除外）")
                rw[key] = rw.get(key, 0) + 1
            stage = res[True][1].get(i) or (STAGE_CONF if a is not None and not a[0] else "")
            if not stage:
                continue
            s = st.setdefault(stage, {"n": 0, "tp_lost": 0, "fp_removed": 0})
            s["n"] += 1
            s["tp_lost" if b[0] == "一致" else "fp_removed"] += 1
    return {"before_tp": tp_b, "after_tp": tp_a, "stages": st, "rewrites": [{"from": k[0], "to": k[1], "before": k[2], "after": k[3], "n": n} for k, n in sorted(rw.items())]}


def topics_and_ja(parsed: dict, docs: list[dict], heads: dict) -> dict:
    """全部入りの指示の返事の、話題の語（topics）と日本語の概要（ja）の様子（質の採点はしない）。"""
    n_art = len(docs)
    topics = rejected = matched = ja_bad = 0
    ja_len = []
    for doc in docs:
        aid = int(doc["article_id"])
        item = parsed["got"].get(aid) or {}
        gk = score._gkeys  # 正解の物の表記
        gold_keys = [gk(g) for g in doc["entities"]]
        h = heads.get(aid, {"title": "", "source": ""})
        for t in item.get("topics", []):
            topics += 1
            if thing_filter.reject(t, "other", source=h["source"], title=h["title"]):
                rejected += 1
            tk = names.variants(t)
            if any(names.same_thing(tk, k) for k in gold_keys):
                matched += 1
        ja = item.get("ja", "")
        if not ja or not _JA.search(ja):
            ja_bad += 1
        else:
            ja_len.append(len(ja))
    return {"articles": n_art, "topics": topics, "topics_per_article": topics / n_art if n_art else 0.0, "topics_rejected": rejected,
            "topics_gold_match": matched, "ja_bad": ja_bad, "ja_bad_rate": ja_bad / n_art if n_art else 0.0,
            "ja_avg_len": sum(ja_len) / len(ja_len) if ja_len else 0.0}


def evaluate(raw: dict, db: Path, gold_dir: Path) -> dict:
    parsed = read_parts(raw)
    heads, media, org = _db_inputs(db)
    in_raw = set(parsed["ids"])
    all_docs = [d for d in gold.load(gold_dir) if d["status"] == "ok" and int(d["article_id"]) in in_raw]
    out = {"model": raw.get("model", ""), "provider": raw.get("provider", ""), "mode": raw.get("mode", "extract"), "wall_seconds": raw.get("wall_seconds", 0),
           "parts": len(raw["parts"]), "failed": parsed["failed"], "broken": parsed["broken"], "articles": len(all_docs),
           "no_extract": sum(1 for d in all_docs if not (parsed["got"].get(int(d["article_id"])) or {}).get("extract")), "splits": {}}
    for sp in gold.SPLITS:
        docs = [d for d in gold.split(all_docs, sp) if d["status"] == "ok"]
        out["splits"][sp] = {
            "before": score.summarize(_score(docs, parsed, heads, media, org, False)),
            "after": score.summarize(_score(docs, parsed, heads, media, org, True)),
        }
    out["stages"] = stages([d for d in gold.split(all_docs, "all") if d["status"] == "ok"], parsed, heads, media, org)
    if out["mode"] == "full":
        out["topics_ja"] = topics_and_ja(parsed, all_docs, heads)
    return out


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def render(results: list[dict], meta: dict) -> str:
    L = ["# 保存した返事の採点（eval-extract --replies）", "",
         f"- DB: `{meta['db']}`（読み取り専用）・正解: `{meta['gold']}`・関係は確かさ {MIN_CONF} 以上だけを数える（文脈に出す閾値 kg.REL_SHOW_MIN）",
         "- 「前」＝本番の検査（prep.parse）まで。「後」＝さらに #87 の後処理（物の整え・除外・述語の選び直し・確かさの付け直し）を記憶の中で当てた結果。",
         f"- 後処理で**未適用**: {'／'.join(NOT_APPLIED)}", ""]
    for sp, label in (("all", "全部"), ("dev", "開発用（id 昇順の偶数番目）"), ("confirm", "確認用（id 昇順の奇数番目）")):
        L += [f"## {label}", "",
              "| モデル | 指示の形 | 後処理 | 壁時計(秒) | 失敗の塊 | JSON 壊れの塊 | 記事 | 物 P | 物 R | 物 F1 | 種類の正しさ | 関係 P | 関係 R | 述語違い | 主張 R |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in results:
            for when, name in (("before", "前"), ("after", "後")):
                s = r["splits"][sp][when]
                e, rel, t = s["entity"], s["relation"], s["type"]
                L.append(f"| {r['model']} | {'全部入り' if r['mode'] == 'full' else '取り出しだけ'} | {name} | {r['wall_seconds']} | {r['failed']}/{r['parts']} | {r['broken']}/{r['parts']} | {s['articles']} | "
                         f"{_pct(e['p'])} | {_pct(e['r'])} | {_pct(e['f1'])} | {_pct(t['ok'] / t['n']) if t['n'] else '-'} | {_pct(rel['p'])} | {_pct(rel['r'])} | "
                         f"{s['relation_classes'].get('述語違い', 0)}（{rel['db']} 本中） | {_pct(s['claims']['r'])} |")
        L.append("")
    L += ["## 後処理の段ごとの内訳（全部）", "",
          "元の返事の関係 1 本ずつを、前（後処理なし）で当たりだったか・はずれだったかで数える。「TP を失う」＝前で正解と一致していたのに、その段で捨てた（確かさが閾値未満は文脈に出さない側へ落とした）。「FP を消す」＝前ではずれだったものを捨てた。", "",
          "| モデル | 段 | 捨てた本数 | TP を失う | FP を消す |", "|---|---|---|---|---|"]
    for r in results:
        for stage, s in sorted(r["stages"]["stages"].items()):
            L.append(f"| {r['model']} | {stage} | {s['n']} | {s['tp_lost']} | {s['fp_removed']} |")
        L.append(f"| {r['model']} | （当たり TP の合計） | | 前 {r['stages']['before_tp']} → 後 {r['stages']['after_tp']} | |")
    rws = [(r["model"], w) for r in results for w in r["stages"]["rewrites"]]
    if rws:
        L += ["", "述語の選び直し（rewrite）: 前の分類 → 後の分類", "", "| モデル | 述語 | 前 | 後 | 本数 |", "|---|---|---|---|---|"]
        L += [f"| {m} | {w['from']} → {w['to']} | {w['before']} | {w['after']} | {w['n']} |" for m, w in rws]
    L.append("")
    full = [r for r in results if r.get("topics_ja")]
    if full:
        L += ["## 全部入りの指示: 話題の語（topics）と日本語の概要（ja）", "",
              "| モデル | 記事 | topics/記事 | topics の除外対象（一般語・媒体・断片）| topics が正解の物と一致 | ja が空か日本語でない | ja の平均の長さ |", "|---|---|---|---|---|---|---|"]
        for r in full:
            t = r["topics_ja"]
            L.append(f"| {r['model']} | {t['articles']} | {t['topics_per_article']:.2f} | {_pct(t['topics_rejected'] / t['topics']) if t['topics'] else '-'}（{t['topics_rejected']}/{t['topics']}） | "
                     f"{_pct(t['topics_gold_match'] / t['topics']) if t['topics'] else '-'}（{t['topics_gold_match']}/{t['topics']}） | {_pct(t['ja_bad_rate'])}（{t['ja_bad']}/{t['articles']}） | {t['ja_avg_len']:.0f} 文字 |")
        L.append("")
    L += ["## 限界", "",
          "- 抽出器へ送った題＋抜粋（raw の source_texts）を「入力」として扱う。本文は読まない（DB から読むのは題・取得元だけ）。",
          "- 返事は 1 回ずつ（回ごとにぶれる）。正解は小標本なので、モデルの順位づけの目安であり、小さな差は誤差。", ""]
    return "\n".join(L)


def main(files: list[str], db: Path, gold_dir: Path, out: Path | None, json_out: Path | None) -> int:
    results = [evaluate(load_raw(Path(f)), db, gold_dir) for f in files]
    text = render(results, {"db": str(db), "gold": str(gold_dir)})
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        print(text)
    if json_out:
        from .__main__ import jsonable

        json_out.write_text(json.dumps(jsonable(results), ensure_ascii=False, indent=1), encoding="utf-8")
    return 0
