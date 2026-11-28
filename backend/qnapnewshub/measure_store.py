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

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from qnapnewshub import bench, kg
from qnapnewshub import measure_vocab as mv
from qnapnewshub.db import Claim, Document, Measurement, MeasurementCond, MeasurementConflict

LEGACY_EXTRACTOR = "legacy:claims"


def _cond_pairs(conds) -> list[tuple[str, str]]:
    """fingerprint 用の (key, value_norm) の整列済みペア。空の値は数えない。"""
    if not conds:
        return []
    items = conds.items() if isinstance(conds, dict) else conds
    return sorted((str(k), str(v)) for k, v in items if v not in (None, ""))


def fingerprint(doc_id, entity_id, subject_text, metric_id, value, unit, conds, block_id, span_start,
                claim_id=None) -> str:
    """MEASUREMENT 2.7 の式。対象は entity_id（無ければ subject_text）、位置は block_id（無ければ span_start）。
    値は repr(float)（6 桁で丸めず 7 桁以上でも衝突させない）、条件は (key, value_norm) を整列するので、
    同じ入力なら必ず同じ鍵になる。claim_id は移行分だけが持ち、同じ値・同じ条件の別の主張を 1 件にまとめない。"""
    identity = [doc_id, entity_id if entity_id is not None else subject_text, metric_id,
                repr(float(value)), unit, _cond_pairs(conds), block_id if block_id else span_start]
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


def domain_of(metric: str, text: str = "", unit: str = "") -> str:
    """metric_id（または kind, text, unit）から分野名（measure_vocab.DOMAINS の鍵）を返す。定義の表は作らない。"""
    mid = metric_of(metric, text, unit) if (text or unit) else metric
    if mid.startswith("llm.") or mid == "benchmark":
        return "llm_perf"
    if mid.startswith("price.") or mid == "price":
        return "price"
    return ""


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
    claim_id と中身で判定して増やさない。指紋の式を変えても冪等）。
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
    migrated = {tuple(row) for row in db.execute(
        select(Measurement.claim_id, Measurement.doc_id, Measurement.subject_text,
               Measurement.value, Measurement.unit, Measurement.metric_id)
        .where(Measurement.extractor == LEGACY_EXTRACTOR,
               Measurement.claim_id.is_not(None))).all()}

    usable: list[tuple[Claim, float, str]] = []
    for claim in claims:
        result["scanned"] += 1
        value, unit = bench.parse_value(claim.value, claim.text)
        if value is None or not math.isfinite(value):
            result["skipped"] += 1
            continue
        usable.append((claim, value, unit))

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
        if key in migrated:
            result["skipped"] += 1
            continue
        if fp in existing:
            result["skipped"] += 1
            continue
        existing.add(fp)
        migrated.add(key)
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


def save_drafts(db: Session, *, doc_id, doc_hash, drafts, extractor: str = "rule:c3",
                conflicts=None, supersede: bool = True) -> dict:
    """C3b の下書きを測定の表へ保存する（MEASUREMENT 2.2・2.7・6 章 C3b）。

    fingerprint が同じなら足さない（冪等。指紋は一意なので版が上がっても同じ指紋の行は増やさない）。
    同じ文書・同じ取り出し器の一族で、同じ本文の取り出し直しか、まだ記録の無い本文で今回 active に
    できる行があるときに、今回の取り出しに無い active の測定を superseded にする（消さない）。
    古い本文・古い版の保存し直しや、新しい本文でも superseded と重なるだけの取り出しでは
    active を減らさない（新しい版の測定を失わない）。superseded の行は再保存で active に戻さない。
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
    existing = set(db.scalars(select(Measurement.fingerprint)).all())
    # 失効の判定は保存の前の状態で行う（この回で足した行を「同じ本文」と数えない）。
    before = list(db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)))
    planned: set[str] = set()
    rows: dict[int, Measurement] = {}
    for index, draft in enumerate(drafts):
        conds = draft.get("conds", [])
        pairs = [(c["key"], c.get("value_norm", "")) for c in conds]
        fp = fingerprint(doc_id, None, draft.get("subject_text", ""), draft["metric_id"],
                         draft["value"], draft.get("unit", ""), pairs,
                         draft.get("block_id", ""), draft.get("span_start"))
        planned.add(fp)
        if fp in existing:
            result["skipped"] += 1
            continue
        existing.add(fp)
        row = Measurement(
            doc_id=doc_id, doc_hash=doc_hash, claim_id=None, entity_id=None,
            subject_text=str(draft.get("subject_text", ""))[:2000],
            metric_id=draft["metric_id"], metric_text=str(draft.get("metric_text", ""))[:2000],
            value=float(draft["value"]), value_text=str(draft.get("value_text", ""))[:120],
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
        # まだ記録の無い本文で今回 active にできる行があるとき（新規行を足した、または今回の
        # 指紋が既存の active 行に対応する）だけ。古い本文・古い版の保存し直しや、新しい本文でも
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
        if same_body or (not known_body and (result["added"] or live)):
            for row in active:
                if row.fingerprint in planned:
                    continue                      # 同じ指紋は今回も残る（superseded を active に戻さない）
                row.status = "superseded"
                result["superseded"] += 1
    return result
