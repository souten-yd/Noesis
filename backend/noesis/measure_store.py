"""既存の claims.cond → 測定の表への一度きりの移行（MEASUREMENT 2.2・2.7・C2）。

目的: 既存の主張を消さずに測定の表へ写し、移行の前後で `/metrics/compare` の答えを変えない。
根拠: MEASUREMENT 2.1（作り直せる形）・2.7（fingerprint で同じ測定だけを 1 件にする）・6 章 C2
（加算・やり直し可能・戻せる）。夜の仕事にはまだ繋がない（呼び出しは CLI の一度きりの移行だけ）。
外への通信・LLM は使わない。コミットは呼び出し側が行う。
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from noesis import bench, kg
from noesis.extract import normalize_key
from noesis import measure_vocab as mv
from noesis.db import ArticleEntity, Claim, Document, Entity, EntityAlias, Measurement, MeasurementCond, MeasurementConflict

LEGACY_EXTRACTOR = "legacy:claims"


def _cond_pairs(conds) -> list[tuple[str, str]]:
    """fingerprint 用の (key, value_norm) の整列済みペア。空の値は数えない。"""
    if not conds:
        return []
    items = conds.items() if isinstance(conds, dict) else conds
    return sorted((str(k), str(v)) for k, v in items if v not in (None, ""))


def fingerprint(doc_id, entity_id, subject_text, metric_id, value, unit, conds, block_id, span_start,
                claim_id=None, value_min=None, value_max=None) -> str:
    """MEASUREMENT 2.7 の式。対象は entity_id（無ければ subject_text）、位置は block_id（無ければ span_start）。
    値は repr(float)（6 桁で丸めず 7 桁以上でも衝突させない）、条件は (key, value_norm) を整列するので、
    同じ入力なら必ず同じ鍵になる。範囲は下限（value）と上限（value_max）を足して、下限が同じでも
    上限の違う範囲・点を分ける。claim_id は移行分だけが持ち、同じ値・同じ条件の別の主張を 1 件にまとめない。"""
    identity = [doc_id, entity_id if entity_id is not None else subject_text, metric_id,
                repr(float(value)), unit, _cond_pairs(conds), block_id if block_id else span_start]
    if value_min is not None or value_max is not None:
        identity.append("range")
        identity.append(None if value_min is None else repr(float(value_min)))
        identity.append(None if value_max is None else repr(float(value_max)))
    if claim_id is not None:
        identity.append(claim_id)
    raw = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def metric_of(kind: str, text: str, unit: str) -> str:
    """単位が tok/s なら measure_vocab の指標（llm.*）、価格は price.amount、それ以外は kind のまま。"""
    if unit == "tok/s":
        return mv.metric_id("benchmark", text, unit)
    if kind == "price":
        return "price.amount"
    return kind


# ---- 読む側（bench.compare・kg.history）。measure.read_from=measurements のときだけ使う ----

def read_from(side: str = "compare") -> str:
    """読む元。side は compare（条件つきの比較）か entity（物のカード・kg.history）。claims（今まで）か measurements。設定 measure.read_compare・read_entity。読めなければ claims（安全側）。"""
    from noesis import settings

    try:
        return settings.load()["measure"][f"read_{side}"]
    except Exception:  # noqa: BLE001
        return "claims"


def docs_with_measurements(db: Session, doc_ids: list[int]) -> set[int]:
    """active な測定がある文書。読む元が測定のとき、この文書の claims は読まない（二重に並べない）。"""
    out: set[int] = set()
    ids = sorted({i for i in doc_ids if i})
    for i in range(0, len(ids), 400):
        out.update(db.scalars(select(Measurement.doc_id).where(Measurement.doc_id.in_(ids[i:i + 400]), Measurement.status == "active").distinct()))
    return out


def claim_doc_ids(db: Session, claims: list) -> dict[int, int]:
    """{claim.id: 文書の id}。claims.document_id が無ければ記事の対応（news_documents）から。"""
    from noesis.db import NewsDocument

    out = {c.id: c.document_id for c in claims if c.document_id}
    need = {c.id: c.article_id for c in claims if not c.document_id and c.article_id}
    if need:
        arts = sorted(set(need.values()))
        by_art: dict[int, int] = {}
        for i in range(0, len(arts), 400):
            by_art.update({a: d for a, d in db.execute(select(NewsDocument.news_item_id, NewsDocument.document_id).where(NewsDocument.news_item_id.in_(arts[i:i + 400])))})
        out.update({cid: by_art[a] for cid, a in need.items() if a in by_art})
    return out


def entity_measurements(db: Session, entity_id: int, scopes: list[str], limit: int = 300) -> list[dict]:
    """物の active な測定（新しい順）。{"id", "doc_id", "value", "value_text", "unit", "unit_text", "metric_id", "subject", "at", "cond"（key→値の表記。全部の欄）, 文書の情報}。"""
    rows = db.execute(select(Measurement, Document.source, Document.published_at, Document.url)
                      .join(Document, Document.id == Measurement.doc_id)
                      .where(Measurement.entity_id == entity_id, Measurement.status == "active", Measurement.sensitivity.in_(scopes))
                      .order_by(Measurement.id.desc()).limit(limit)).all()
    conds: dict[int, dict[str, str]] = {}
    ids = [m.id for m, *_ in rows]
    for i in range(0, len(ids), 400):
        for mid, key, text in db.execute(select(MeasurementCond.measurement_id, MeasurementCond.key, MeasurementCond.value_text)
                                         .where(MeasurementCond.measurement_id.in_(ids[i:i + 400]))):
            conds.setdefault(mid, {})[key] = text
    out, seen = [], set()
    for m, src, pub, url in rows:      # 新しい順。表の繰り返し（同じ記事・指標・値・単位・条件）は 1 つにまとめる（保存はそのまま）
        key = (m.doc_id, m.metric_id, m.value, m.unit, m.value_min, m.value_max, tuple(sorted(conds.get(m.id, {}).items())))
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": m.id, "doc_id": m.doc_id, "value": m.value, "value_text": m.value_text, "unit": m.unit, "unit_text": m.unit_text, "metric_id": m.metric_id,
                    "metric_text": m.metric_text, "subject": m.subject_text, "at": m.stated_at or m.created_at, "cond": conds.get(m.id, {}),
                    "source": src, "published_at": pub, "url": url})
    return out


MIN_CONTAINED_KEY = 4          # 部分一致で物を決めるときの、物のキーの最低の長さ（短い名前の誤一致を避ける）


PRODUCT_TYPES = ("model", "software", "product", "game")      # 測定の持ち主にしてよい物の種類（会社・規格・言語・人・場所・方針は結ばない）
ORG_TYPES = ("org",)
SENTENCE_MAX_DISTANCE = 90      # 同じ文の中でも、数値からこれ以上離れた物には結ばない（文字数）
BIND_GENERIC_SENTENCE = False   # subject が小文字の一般名詞のとき、同じ文の製品へ近さで結ぶか（False＝結ばない）
NAMED_MAX_GAP = 200             # subject（物の名前の形）の終わりから数値までの文字数がこれを超えるときは結ばない（同じ文でも、長い列挙・機器の一覧〔inxi の出力など〕では別の項目の数。評価 2026-12-14: 100 文字以上離れた結び付けは約半数が誤り・200 文字以上はほぼ全部が誤り）
BIND_ORG = False          # subject が会社にしか当たらないとき、会社に結ぶか（False＝結ばない。評価 2026-12-13: 結ぶと「会社の製品の数値」が会社に並び、結んだ物の正しさが下がった）
_CODEISH = re.compile(r"--|`|=|[a-z0-9]+_[a-z0-9_]+|[/\\]\w|\w\.\w+\(|\{|\}|<|>")
_ACRONYM = re.compile(r"[A-Z]{2,5}")


def article_entity_names(db: Session, article_id: int) -> list[tuple]:
    """記事に結び付いた物の (id, 名前, キー, 種類)。別名も同じ id・種類で足す（名前の寄せは物の名寄せの結果を使う）。"""
    ents = db.execute(select(Entity.id, Entity.name, Entity.key, Entity.type).join(ArticleEntity, ArticleEntity.entity_id == Entity.id)
                      .where(ArticleEntity.article_id == article_id)).all()
    out = [(i, n, k, t) for i, n, k, t in ents]
    types = {i: t for i, _n, _k, t in ents}
    if types:
        for i, alias in db.execute(select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.entity_id.in_(list(types)))):
            out.append((i, alias, normalize_key(alias), types[i]))
    return out


def subject_is_not_a_thing(subject: str) -> bool:
    """物の名前の形でない subject（結ばない）。形だけで決める（語の表は持たない）: コード（`--`・バッククォート・`=`・snake_case・パス・括弧の記号）、
    小文字だけの語の並び（一般名詞）、数字を含まない 2〜5 文字の大文字の略語（VRAM・RAM・CPU など部品の総称）。"""
    t = str(subject or "").strip()
    if not t or _CODEISH.search(t) or _ACRONYM.fullmatch(t):
        return True
    return subject_is_generic_noun(t)


def subject_is_generic_noun(subject: str) -> bool:
    """小文字だけの英語の語の並び（table・white and yellow）。一般名詞で、持ち主の物でも部品の総称でもない（近さでも物に結ばない）。"""
    t = str(subject or "").strip()
    words = re.findall(r"[A-Za-z]+", t)
    return bool(words) and all(w.islower() for w in words) and not re.search(r"[A-Z0-9]|[^\x00-\x7f]", t)


def _norm_entities(entities) -> list[tuple[int, str, str, str]]:
    return [(e[0], e[1], e[2], e[3] if len(e) > 3 else "product") for e in entities]


def _sentence(text: str, at: int) -> tuple[int, str]:
    a = max((text.rfind(c, 0, at) for c in ("。", "\n", "！", "？", "!", "?")), default=-1)
    a = max(a, text.rfind(". ", 0, at))
    ends = [i for i in (text.find(c, at) for c in ("。", "\n", "！", "？", "!", "?", ". ")) if i >= 0]
    b = min(ends) + 1 if ends else len(text)
    return a + 1, text[a + 1:b]


def _mention_ok(name: str, subject: str) -> bool:
    """subject の中に物の名前（別名）が、別の語の一部でなく・ハイフンや斜線でつながる派生（-Lite・-uncensored・org/model）でなく現れるか。
    「MiniMax-H3-Lite」を MiniMax-H3 に、「zai-org/glm-5.3-uncensored」を GLM-5.3 に結ばない（派生は別の物）。大きさ（70B）・空白区切りの語は許す。"""
    n, t = name.casefold().strip(), subject.casefold()
    if not n:
        return False
    at = t.find(n)
    while at >= 0:
        before = t[at - 1] if at else ""
        after = t[at + len(n)] if at + len(n) < len(t) else ""
        nxt = t[at + len(n) + 1] if at + len(n) + 1 < len(t) else ""
        if not (before.isalnum() or before == "-" or before == "_" or before == "/") and not after.isalnum() and not (after in ("-", "_", "/") and nxt.isalnum()):
            return True
        at = t.find(n, at + 1)
    return False


def _mentions(text: str, lo: int, hi: int, products: list[tuple[int, str]], cell: tuple[int, int] | None, head: tuple[int, int] | None, at: int, end_at: int = 0) -> dict[int, int]:
    """text[lo:hi] に出る製品の物 → 数値（at）からの近さ（文字数）。表の行（cell・head が与えられたとき）は、数値のセルと行頭のセルの中の言及だけ。"""
    low = text[lo:hi].casefold()
    near: dict[int, int] = {}
    for i, n in products:
        nl = n.casefold()
        best = None
        for m in re.finditer(re.escape(nl), low):
            q = lo + m.start()
            if cell is not None and not ((cell[0] <= q <= cell[1]) or (head is not None and head[0] <= q <= head[1])):
                continue
            if (q > lo and (low[m.start() - 1].isalnum() or low[m.start() - 1] == "_") and nl[0].isalnum() and nl[0].isascii()) or (m.end() < len(low) and (low[m.end()].isalnum() or low[m.end()] == "_") and nl[-1].isalnum() and nl[-1].isascii()):
                continue                  # 別の語の一部（macOS の mac・関数名 sqlite_put_sky_patch の sqlite）は言及でない
            if cell is None and q >= end_at and not _AFTER_OWNER.match(text[end_at:q]):
                continue                  # 数値より後ろの言及は持ち主でない（「32MB SPI NOR flash … Ubuntu 26.04」）。「1,599 ドルの MacBook」「$20 for Claude」のようにつながるときだけ持ち主
            d = min(abs(q - at), abs(q + len(nl) - at))
            best = d if best is None else min(best, d)
        if best is not None:
            near[i] = best
    return near


_AFTER_OWNER = re.compile(r"^(?![^、。,.;:!?！？\n]{0,40}(?:[はがをにでともへ]|から|より|\b(?:from|with|by|vs|than|to|in|at|as|and|but|or|that|which|is|are|was|were|has|have)\b))[^、。,.;:!?！？\n（）()]{0,40}$", re.I)      # 数値（と単位）の直後から言及までが、読点・文を切る記号・格助詞・前置詞・動詞をはさまない短い名詞句だけ（「15.6 型ゲーミングノートPC『X』」「55-inch F8D Fire TV」「$20 for Claude」）。日本語・英語とも持ち主が数値の後ろに続く形
_VENUE_BEFORE = re.compile(r"(?:\bon|\bat|\bfrom|\bvia|@)\s*$", re.I)
_VARIANT_AFTER = re.compile(r"(?:[-_/][A-Za-z0-9]|[ \t]+[A-Z][A-Za-z0-9]*\b)")


TABLE_ROW_MAX_CHARS = 600       # 表の行がこれより長いときは表でなく、セルに貼られた出力・ログ（inxi の出力など）。行・セルで持ち主を決めず、文章と同じに扱う


def _in_table(blocks: list[dict], d: dict) -> bool:
    return any(b.get("id") == d.get("block_id") and b.get("kind") == "table_row" and b.get("end", 0) - b.get("start", 0) <= TABLE_ROW_MAX_CHARS for b in blocks)


def _too_far(d: dict, in_table: bool = False) -> bool:
    """subject（数値の前にある言及）から数値までが NAMED_MAX_GAP 文字を超えるか（表の行は除く）。"""
    a, b = d.get("subject_end"), d.get("span_start")
    return a is not None and b is not None and not in_table and 0 <= b - a > NAMED_MAX_GAP


def _after_the_number(text: str, d: dict, in_table: bool = False) -> bool:
    """subject の言及が数値より後ろにあり、つながる語（の・for・的な短い名詞句）でない形か（表の行は除く）。"""
    a = d.get("subject_start")
    end = d.get("span_end") or 0
    return a is not None and a >= end and not in_table and not _AFTER_OWNER.match(text[end:a])


def _not_the_owner(text: str, d: dict, in_table: bool = False) -> bool:
    """subject の言及が、その数値の持ち主でない形か。
    ①「on / at / from / via」に導かれる名前は売り場・機材・出どころ（「$19.50 (-30%) on Steam」の Steam。前の値の売り場を次の値の持ち主にしない）。
    ②表の行でないとき、言及が数値の**後ろ**にあるものは持ち主にしない（「17万9800円、…「OPPO Find X10 Pro Max」が22万4800円」の前の値を後ろの機種へ結ばない。値の持ち主は値の前に出る）。
    ③言及の直後に型番・版がつながる名前（「Seedance 2.5 Flash」「OPPO Find X10 Pro Max」「S2725DSM-A」の前半）は派生の別の物。"""
    a, b = d.get("subject_start"), d.get("subject_end")
    if a is None or b is None or b > len(text):
        return False
    if _VENUE_BEFORE.search(text[max(0, a - 12):a]):
        return True
    if a >= (d.get("span_end") or 0) and not in_table:
        return True
    return bool(_VARIANT_AFTER.match(text[b:b + 24]))


def bind_entities(drafts: list[dict], entities: list[tuple], text: str = "") -> dict:
    """測定を同じ記事の物（entities）に結び付けて draft["entity_id"] を入れる（無ければ入れない＝測定だけ持つ）。推測しない。
    **subject が物の名前の形のとき（subject_is_not_a_thing でないとき）は、subject だけで決める**。当たらなければ結ばない（近さで別の物に結ばない。
    記事の一覧・表で、別の商品の値が記事の 1 つの物に並ぶ誤りの元だった。評価 2026-12-13）。
      ①subject のキーが完全に同じ物。無ければ、subject のキーに含まれる物のうち一番長いもの（4 文字以上。_mention_ok を満たすもの。派生の -Lite・org/model は結ばない）。同じ長さで別の物が並べば結ばない。
      ②当たった物が製品の種類（PRODUCT_TYPES）でなければ（会社・規格・言語・人・場所…）結ばない（BIND_ORG が真のときだけ会社）。
    **subject が空・物の名前の形でない（コード・一般名詞・部品の総称の略語）ときだけ**、text（記事の本文）が渡されていれば、測定と同じ文に出る製品の物がちょうど 1 つ（近さ 90 文字以内）のときそれに結ぶ。
    表の行では、数値のセルと行頭のセルの中の言及だけを見る（別の列の物は、その値の持ち主でない。「炊飯器 | ChatGPT | … | 約23,800円」）。別の語の一部（macOS の mac）は言及でない。
    draft["entity_match"] に exact / contained / sentence / org を残す（評価の表用）。戻し値は数え。"""
    from noesis import measure_blocks as mb

    ents = _norm_entities(entities)
    by_key: dict[str, set[int]] = {}
    names_of: dict[str, list[str]] = {}
    for eid, n, key, _t in ents:
        if key:
            by_key.setdefault(key, set()).add(eid)
            names_of.setdefault(key, []).append(n)
    type_of = {e[0]: e[3] for e in ents}
    stat = {"exact": 0, "contained": 0, "sentence": 0, "org": 0, "none": 0, "ambiguous": 0, "blocked": 0}
    products = [(i, n) for i, n, _k, t in ents if t in PRODUCT_TYPES and len(normalize_key(n)) >= 3]
    blocks = mb.parse_blocks(text) if text and any(d.get("span_start") is not None or d.get("subject_start") is not None for d in drafts) else []
    for d in drafts:
        d.pop("entity_id", None)
        sub = d.get("subject_text", "")
        sk = normalize_key(sub)
        chosen, how, org = None, "", None
        if d.get("foreign_owner"):
            stat["blocked"] += 1           # subject と数値の間に別の固有名が挟まる（別の名前の値）。結ばない
            continue
        named = bool(sk) and not subject_is_not_a_thing(sub)
        if named:
            hit = by_key.get(sk)
            how = "exact"
            if hit is None:
                how = "contained"
                best = max((len(k) for k, ns in names_of.items() if len(k) >= MIN_CONTAINED_KEY and k in sk and any(_mention_ok(n, sub) for n in ns)), default=0)
                hit = {e for k, ids in by_key.items() if len(k) == best and best and k in sk and any(_mention_ok(n, sub) for n in names_of[k]) for e in ids}
            if len(hit or ()) > 1:
                stat["ambiguous"] += 1
            elif hit:
                eid = next(iter(hit))
                if type_of.get(eid) in PRODUCT_TYPES:
                    chosen = eid
                elif type_of.get(eid) in ORG_TYPES:
                    org = eid
                else:
                    stat["blocked"] += 1
            else:
                stat["none"] += 1            # 物の名前の形だが、記事の物に当たらない（一覧の別の商品など）。近さでは結ばない
                continue
        elif sk:
            stat["blocked"] += 1
            if not BIND_GENERIC_SENTENCE and subject_is_generic_noun(sub):
                # 小文字の一般名詞（table）が持ち主の数を、同じ文の別の物に結ばない。記事の物そのもの（製品の種類）なら（imatrix・tractor）その物に結ぶ。
                # コード・部品の総称の略語（VRAM）は同じ文の製品へ（空の subject と同じ）
                hit = by_key.get(sk) or set()
                if len(hit) == 1 and type_of.get(next(iter(hit))) in PRODUCT_TYPES and not (text and _after_the_number(text, d, _in_table(blocks, d))):
                    d["entity_id"], d["entity_match"] = next(iter(hit)), "exact"
                    stat["exact"] += 1
                else:
                    stat["none"] += 1
                continue
        if named and text and (chosen is not None or org is not None) and _not_the_owner(text, d, _in_table(blocks, d)):
            chosen = org = None            # 数値の持ち主でない（売り場・派生の別の型番）。結ばない
            stat["blocked"] += 1
        elif named and (chosen is not None or org is not None) and _too_far(d, _in_table(blocks, d)):
            chosen = org = None            # subject が数値から遠すぎる（長い列挙・機器の一覧）。結ばない
            stat["blocked"] += 1
        if not named and text and d.get("span_start") is not None:
            # subject が空・物の名前でないときだけ: 同じ文（表の行は数値のセルと行頭のセル）に出る製品のうち、数値に一番近い 1 つ（同じ距離で別の物が並べば決めない）
            at = d["span_start"]
            off, sent = _sentence(text, at)
            lo, hi = off, off + len(sent)
            cell = head = None
            block = next((b for b in blocks if b.get("id") == d.get("block_id")), None) or next((b for b in blocks if b["start"] <= at < b["end"]), None)
            if block is not None:
                lo, hi = max(lo, block["start"]), min(hi, block["end"])
                if block.get("kind") == "table_row" and block.get("cells"):
                    lo, hi = block["start"], block["end"]
                    cell = next(((c["start"], c["end"]) for c in block["cells"] if c["start"] <= at <= c["end"]), None)
                    head = next(((c["start"], c["end"]) for c in block["cells"] if c["col"] == 0), None)
                    if cell is None:
                        lo = hi = at
            near = _mentions(text, lo, hi, products, cell, head, at, d.get("span_end") or at) if hi > lo else {}
            if near:
                top = min(near.values())
                tops = [i for i, dist in near.items() if dist == top]
                if len(tops) == 1 and top <= SENTENCE_MAX_DISTANCE:
                    chosen, how = tops[0], "sentence"
        if chosen is None and org is not None and BIND_ORG:
            chosen, how = org, "org"
        if chosen is None:
            stat["none"] += 1
            continue
        d["entity_id"] = chosen
        d["entity_match"] = how
        stat[how] += 1
    return stat


def _undo(db: Session, *, dry_run: bool, limit: int | None) -> dict:
    rows = list(db.scalars(select(Measurement).where(Measurement.extractor == LEGACY_EXTRACTOR)))
    if limit is not None:
        rows = rows[:limit]
    result = {"scanned": len(rows), "added": 0, "skipped": 0, "undone": len(rows)}
    if not dry_run and rows:
        ids = [row.id for row in rows]
        # 明示的に子を消す（外部キーの ON DELETE CASCADE が無い DB でも戻せるように）。
        db.execute(delete(MeasurementCond).where(MeasurementCond.measurement_id.in_(ids)))
        db.execute(delete(MeasurementConflict).where(MeasurementConflict.measurement_id.in_(ids)))
        db.execute(delete(Measurement).where(Measurement.id.in_(ids)))
    return result


def migrate_claims(db: Session, *, dry_run: bool = False, undo: bool = False, limit: int | None = None) -> dict:
    """値の読める claims を測定へ写す。2 回流しても added は 0（fingerprint の集合で確かめる）。
    undo=True は extractor='legacy:claims' の測定だけを消す（conds/conflicts は CASCADE。claims は触らない）。
    dry_run は数えるだけで何も書かない（文書の同期もしない）。戻し値は scanned/added/skipped/undone。
    条件は claims.cond だけを写し、文からの規則は足さない（2.1「推測で埋めない」・④「元の cond と同じ」）。
    指紋には claim_id を入れるので、cond の空な旧行でも主張と 1:1 になり、同じ値・同じ条件の別の主張を
    1 件にまとめない（P1）。同じ主張を 2 回流したときだけ skip する（旧版の指紋で移行済みの DB でも
    claim_id と中身で判定して増やさない。指紋の式を変えても冪等）。保存済みの単位も正規化して
    照合するので、旧版が小文字のまま保存した DB（gb・usd）でも 2 件に増やさない。
    C5 で compare を測定の表へ移すときに見直す（C2 では compare は claims のまま）。"""
    if undo:
        return _undo(db, dry_run=dry_run, limit=limit)
    result = {"scanned": 0, "added": 0, "skipped": 0, "undone": 0}
    claims = list(db.scalars(select(Claim).where(Claim.value != "").order_by(Claim.id)))
    if limit is not None:
        claims = claims[:limit]
    existing = set(db.scalars(select(Measurement.fingerprint)).all())
    # 旧版の指紋（claim_id 無し・6 桁丸め）で移行済みの DB でも増やさない。
    # 判定は「claim_id と中身（文書・文・値・単位・指標）が同じ」とき。claim を作り直して id が
    # 再利用されても、中身が違えば別の主張として写す。--undo で消した後は再び写せる。
    # 中身が同じでも claims.cond が後から変わっていたら、その測定の条件だけを入れ替える（claims は触らない）。
    migrated: dict[tuple, Measurement] = {}
    for row in db.scalars(select(Measurement).where(Measurement.extractor == LEGACY_EXTRACTOR,
                                                   Measurement.claim_id.is_not(None))):
        # 旧版は単位を小文字のまま保存した（usd・gb）。照合の鍵は今の正規化に揃える
        # （揃えないと同じ測定を新しい行として足してしまう。冪等の破れ）。
        migrated[(row.claim_id, row.doc_id, row.subject_text, row.value,
                  mv.canonical_unit(row.unit), row.metric_id)] = row
    old_conds: dict[int, dict[str, str]] = {}
    for measurement_id, key, norm in db.execute(
            select(Measurement.id, MeasurementCond.key, MeasurementCond.value_norm)
            .join(Measurement, Measurement.id == MeasurementCond.measurement_id)
            .where(Measurement.extractor == LEGACY_EXTRACTOR)):
        old_conds.setdefault(measurement_id, {})[key] = norm

    usable: list[tuple[Claim, float, str]] = []
    for claim in claims:
        result["scanned"] += 1
        value, unit = bench.parse_value(claim.value, claim.text)
        if value is None or not math.isfinite(value):
            result["skipped"] += 1
            continue
        usable.append((claim, value, mv.canonical_unit(unit)))

    docs = kg.docs_of_articles(db, [c.article_id for c, _, _ in usable if c.document_id is None and c.article_id is not None])
    if not dry_run:
        # 対応が無い記事だけを元の記事から冪等に対応づける（勝手に文書を作らない）。
        missing = sorted({c.article_id for c, _, _ in usable if c.document_id is None and c.article_id is not None and c.article_id not in docs})
        if missing:
            kg.sync_documents(db, missing)
            # 先に引いた対応済みの分を失わない（混在していても冪等に）。
            docs = {**docs, **kg.docs_of_articles(db, missing)}

    added: list[tuple[Measurement, Claim, dict]] = []
    for claim, value, unit in usable:
        doc_id = claim.document_id
        if doc_id is None:
            found = docs.get(claim.article_id)
            doc_id = found[0] if found else None
        if doc_id is None and dry_run and claim.article_id is not None:
            # 確認だけなので文書を作らない。記事 id を負の置き換えにして「写せる主張」として数える。
            doc_id = -claim.article_id
        if doc_id is None:
            result["skipped"] += 1
            continue
        cond = bench.clean_cond(bench.cond_of(claim.cond))
        norm = {key: mv.normalize_condition(key, text) for key, text in cond.items()}
        metric = metric_of(claim.kind, claim.text, unit)
        fp = fingerprint(doc_id, claim.entity_id, claim.text, metric, value, unit, norm, "", None,
                         claim_id=claim.id)
        key = (claim.id, doc_id, claim.text[:2000], value, unit, metric)
        prior = migrated.get(key)
        if prior is not None:
            if old_conds.get(prior.id, {}) == norm:
                result["skipped"] += 1
                continue
            if not dry_run:
                if fp != prior.fingerprint:
                    if fp in existing:      # 同じ指紋の行が既にある（旧版の重複など）。増やさない
                        result["skipped"] += 1
                        continue
                    existing.discard(prior.fingerprint)
                    prior.fingerprint = fp
                    existing.add(fp)
                db.execute(delete(MeasurementCond).where(MeasurementCond.measurement_id == prior.id))
                for cond_key in bench.COND_KEYS:
                    if cond_key in cond:
                        db.add(MeasurementCond(measurement_id=prior.id, key=cond_key,
                                               value_text=cond[cond_key], value_norm=norm[cond_key],
                                               scope="legacy", span_start=None, span_end=None,
                                               extractor=LEGACY_EXTRACTOR, confidence="none"))
                old_conds[prior.id] = dict(norm)
            result["added"] += 1          # 条件を入れ替えた分も「書いた」として数える
            continue
        if fp in existing:
            result["skipped"] += 1
            continue
        existing.add(fp)
        result["added"] += 1
        if dry_run:
            continue
        row = Measurement(doc_id=doc_id, doc_hash="", claim_id=claim.id, entity_id=claim.entity_id,
                          subject_text=claim.text[:2000], metric_id=metric, metric_text="", value=value,
                          value_text=claim.value[:120], unit=unit, unit_text="", stat="unknown", method="unknown",
                          scenario="unknown", measured_at=None, stated_at=claim.stated_at,
                          sensitivity=claim.sensitivity, ai_use=claim.ai_use, span_start=None, span_end=None,
                          block_id="", extractor=LEGACY_EXTRACTOR, confidence="none", status="active", fingerprint=fp)
        db.add(row)
        db.flush()      # MeasurementCond の外部キーを埋める（コミットは呼び出し側）
        added.append((row, claim, cond))

    for row, _claim, cond in added:
        for key in bench.COND_KEYS:
            if key in cond:
                db.add(MeasurementCond(measurement_id=row.id, key=key, value_text=cond[key],
                                       value_norm=mv.normalize_condition(key, cond[key]), scope="legacy",
                                       span_start=None, span_end=None, extractor=LEGACY_EXTRACTOR, confidence="none"))
    return result


def claim_cond_from_measurements(db: Session, claim_id: int) -> dict:
    """移行した測定の条件から、claims.cond と同じ形（COND_KEYS 順の dict）を作り直す。
    同じ欄に違う値があれば確定させない（MEASUREMENT 2.7）。コミットは不要（読むだけ）。"""
    rows = db.execute(select(MeasurementCond.key, MeasurementCond.value_text, MeasurementCond.value_norm)
                      .join(Measurement, Measurement.id == MeasurementCond.measurement_id)
                      .where(Measurement.claim_id == claim_id, Measurement.extractor == LEGACY_EXTRACTOR)).all()
    found: dict[str, tuple[str, str] | None] = {}
    for key, text, norm in rows:
        if key not in found:
            found[key] = (text, norm)
        elif found[key] is not None and found[key][1] != norm:
            found[key] = None
    return {key: found[key][0] for key in bench.COND_KEYS if found.get(key)}


def _extractor_family(extractor: str) -> str:
    """取り出し器の一族（版より前の部分）。'rule:c3' と 'rule:c3b' は同じ一族。"""
    return str(extractor or "").split(":", 1)[0]


def _draft_fingerprint(doc_id, draft: dict) -> str:
    pairs = [(c["key"], c.get("value_norm", "")) for c in draft.get("conds", [])]
    return fingerprint(doc_id, draft.get("entity_id"), draft.get("subject_text", ""), draft["metric_id"],
                       draft["value"], draft.get("unit", ""), pairs,
                       draft.get("block_id", ""), draft.get("span_start"),
                       value_min=draft.get("value_min"), value_max=draft.get("value_max"))


def _existing_fingerprints(db: Session, fps: list[str]) -> set[str]:
    """fps のうち、測定の表に既にある指紋（fingerprint の一意の索引で引く。500 件ずつ）。"""
    uniq = sorted(set(fps))
    found: set[str] = set()
    for i in range(0, len(uniq), 500):
        found.update(db.scalars(select(Measurement.fingerprint).where(Measurement.fingerprint.in_(uniq[i:i + 500]))))
    return found


def save_drafts(db: Session, *, doc_id, doc_hash, drafts, extractor: str = "rule:c3",
                conflicts=None, supersede: bool = True) -> dict:
    """C3b の下書きを測定の表へ保存する（MEASUREMENT 2.2・2.7・6 章 C3b）。

    fingerprint が同じなら足さない（冪等。指紋は一意なので版が上がっても同じ指紋の行は増やさない）。
    同じ文書・同じ取り出し器の一族で、同じ本文の取り出し直しか、まだ記録の無い本文で今回 active に
    できる行があるときに、今回の取り出しに無い active の測定を superseded にする（消さない）。
    新しく見た本文で以前と同じ指紋（同じ測定）が再び出たときは、その superseded の行を最新の本文の
    取り出しとして active に戻す（値が前の版に戻ったときに status が逆転しない。区分・位置・表示も
    今回の下書きに合わせる）。古い本文・古い版の保存し直しや、新しい本文でも superseded と重なる
    だけの取り出しでは active を減らさない（新しい版の測定を失わない）。古い本文を保存し直した
    ときも、別の本文（最新の取り出し）の active は失効させない（失効は保存した本文の行だけ）。
    同じ本文の再保存では superseded の行を active に戻さない（戻すのは、まだ記録の無い本文で
    同じ指紋が再び出たときだけ）。
    別の文書・別の一族の行は失効させない。食い違いは MeasurementConflict に残し、
    その欄は下書きから落とす。区分は文書から引き継ぐ（緩めない）。コミットは呼び出し側が行う。
    conflicts は analyze の戻し値をそのまま渡す（下書き側の 'conflicts' も読む）。
    supersede=False は一部分だけを渡す表示用の呼び出し（--limit で切った場合など）で使い、
    今回の下書きに無いからといって古い測定を失効させない。
    """
    result = {"added": 0, "skipped": 0, "superseded": 0, "conflicts": 0}
    drafts = list(drafts or [])
    doc = db.get(Document, doc_id)
    sensitivity = doc.sensitivity if doc else "confidential"   # 文書が無いときは fail-closed
    ai_use = doc.ai_use if doc else "local_only"
    stated_at = doc.published_at if doc else None

    # 指紋は DB で一意。別の版・別の文書の指紋とも混ぜず、既にある指紋は足さない。
    # 全指紋（本番で約 8.5 万件）を毎回読まない（QNAP の読み書きを最小に）。この記事の下書きの指紋だけを、一意の索引で引く（結果は全件を読むのと同じ）。
    existing = _existing_fingerprints(db, [_draft_fingerprint(doc_id, d) for d in drafts])
    # 失効の判定は保存の前の状態で行う（この回で足した行を「同じ本文」と数えない）。
    before = list(db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)))
    planned: set[str] = set()
    rows: dict[int, Measurement] = {}
    draft_by_fp: dict[str, dict] = {}
    for index, draft in enumerate(drafts):
        conds = draft.get("conds", [])
        fp = _draft_fingerprint(doc_id, draft)
        planned.add(fp)
        draft_by_fp.setdefault(fp, draft)
        if fp in existing:
            result["skipped"] += 1
            continue
        existing.add(fp)
        row = Measurement(
            doc_id=doc_id, doc_hash=doc_hash, claim_id=None, entity_id=draft.get("entity_id"),
            subject_text=str(draft.get("subject_text", ""))[:2000],
            metric_id=draft["metric_id"], metric_text=str(draft.get("metric_text", ""))[:2000],
            value=float(draft["value"]),
            value_min=None if draft.get("value_min") is None else float(draft["value_min"]),
            value_max=None if draft.get("value_max") is None else float(draft["value_max"]),
            value_text=str(draft.get("value_text", ""))[:120],
            unit=draft.get("unit", ""), unit_text=str(draft.get("unit_text", ""))[:80],
            stat=draft.get("stat", "unknown"), method=draft.get("method", "unknown"),
            scenario=draft.get("scenario", "unknown"), measured_at=None, stated_at=stated_at,
            sensitivity=sensitivity, ai_use=ai_use,
            span_start=draft.get("span_start"), span_end=draft.get("span_end"),
            block_id=draft.get("block_id", ""), extractor=extractor,
            confidence=draft.get("confidence", "exact"), status="active", fingerprint=fp,
        )
        db.add(row)
        db.flush()                          # MeasurementCond / Conflict の外部キーを埋める
        rows[index] = row
        for cond in conds:
            db.add(MeasurementCond(
                measurement_id=row.id, key=cond["key"], value_text=cond.get("value_text", ""),
                value_norm=cond.get("value_norm", ""), scope=cond.get("scope", "explicit"),
                span_start=cond.get("span_start"), span_end=cond.get("span_end"),
                extractor=extractor, confidence=cond.get("confidence", "exact"),
            ))
        result["added"] += 1

    found: list[tuple[int | None, dict]] = []
    for entry in (conflicts or []):
        found.append((entry.get("measurement_index"), entry))
    for index, draft in enumerate(drafts):
        for entry in draft.get("conflicts", []):
            found.append((index, entry))
    seen: set[tuple] = set()
    unique_found: list[tuple[int | None, dict]] = []
    for index, entry in found:
        marker = (index, entry.get("key"), entry.get("value_a"), entry.get("value_b"),
                  entry.get("scope_a"), entry.get("scope_b"))
        if marker not in seen:
            seen.add(marker)
            unique_found.append((index, entry))
    for index, entry in unique_found:
        row = rows.get(index) if index is not None else None
        if row is None:
            continue                       # 上限で切られた下書きの衝突は保存しない
        # 衝突した scope も残す（表に scope の列が無いので extractor_a/b に "scope:extractor" で入れる）。
        db.add(MeasurementConflict(
            measurement_id=row.id, key=entry["key"],
            value_a=entry.get("value_a", ""), value_b=entry.get("value_b", ""),
            extractor_a=f"{entry.get('scope_a', '')}:{extractor}",
            extractor_b=f"{entry.get('scope_b', '')}:{extractor}",
        ))
        result["conflicts"] += 1

    if supersede and drafts:
        # 失効させるのは、同じ本文の取り出し直し（いま active な本文と同じ doc_hash）か、
        # まだ記録の無い本文で今回 active にできる行があるとき（新規行を足した、今回の
        # 指紋が既存の active 行に対応する、または以前 superseded にした同じ指紋の行を
        # 最新の本文の取り出しとして戻す）だけ。古い本文・古い版の保存し直しや、新しい本文でも
        # 既存の superseded と重なるだけの取り出しでは active を減らさない（新しい版の測定を失わない）。
        # 0 件の保存では何もしない（本文の新旧を順序づける情報が無く、取り出しの失敗と区別できない。C6b）。
        family = _extractor_family(extractor)
        active = [row for row in before if row.status == "active"
                  and _extractor_family(row.extractor) == family]
        same_body = any(row.doc_hash == doc_hash for row in active)
        # 失効してよいかの判定も同じ一族だけで見る（別の一族の行があると失効が止まらない。M-2(b)）。
        known_body = any(row.doc_hash == doc_hash for row in before
                         if _extractor_family(row.extractor) == family)
        live = set(planned) & {row.fingerprint for row in active}
        # まだ記録の無い本文で、以前と同じ測定（同じ指紋）が再び出たら、その行を最新の本文の
        # 取り出しとして active に戻す（h1:60 → h2:75 → h3:60 で 75 が active のまま残る逆転を防ぐ）。
        # 古い本文（既に記録のある doc_hash）の保存し直しでは戻さない（M-2(a)）。
        revived = [row for row in before
                   if not known_body and row.status == "superseded"
                   and _extractor_family(row.extractor) == family
                   and row.fingerprint in planned]
        mixed_bodies = len({row.doc_hash for row in active}) > 1
        if same_body or (not known_body and (result["added"] or (live and not mixed_bodies) or revived)):
            revived_conds: dict[int, dict[str, dict]] = {}
            for row in revived:
                # 最新の本文の取り出しとして戻す。区分・位置・表示も今回の下書きに合わせる
                # （古い本文の位置や区分を残さない）。
                draft = draft_by_fp.get(row.fingerprint, {})
                row.status = "active"
                row.doc_hash = doc_hash
                row.extractor = extractor
                row.sensitivity = sensitivity
                row.ai_use = ai_use
                row.stated_at = stated_at
                row.block_id = str(draft.get("block_id", ""))[:80]
                row.span_start = draft.get("span_start")
                row.span_end = draft.get("span_end")
                row.value_text = str(draft.get("value_text", ""))[:120]
                row.unit_text = str(draft.get("unit_text", ""))[:80]
                row.metric_text = str(draft.get("metric_text", ""))[:2000]
                row.stat = draft.get("stat", row.stat)
                row.method = draft.get("method", row.method)
                row.scenario = draft.get("scenario", row.scenario)
                row.confidence = draft.get("confidence", row.confidence)
                revived_conds[row.id] = {c["key"]: c for c in draft.get("conds", [])}
            if revived_conds:
                # 条件の位置も最新の本文に合わせる（古い本文の位置を残さない）。
                for cond_row in db.scalars(select(MeasurementCond).where(
                        MeasurementCond.measurement_id.in_(list(revived_conds)))):
                    new = revived_conds.get(cond_row.measurement_id, {}).get(cond_row.key)
                    if new is None:
                        continue
                    cond_row.value_text = new.get("value_text", cond_row.value_text)
                    cond_row.scope = new.get("scope", cond_row.scope)
                    cond_row.span_start = new.get("span_start")
                    cond_row.span_end = new.get("span_end")
                    cond_row.extractor = extractor
                    cond_row.confidence = new.get("confidence", cond_row.confidence)
            for row in active:
                if row.fingerprint in planned:
                    continue                      # 同じ指紋は今回も残る（superseded を active に戻さない）
                # 古い本文を保存し直したときに、別の本文（最新の取り出し）の active を落とさない。
                if same_body and row.doc_hash != doc_hash:
                    continue
                row.status = "superseded"
                result["superseded"] += 1
    return result
