"""Noesis の知識（ニュース以外の資料）へ書き込む **唯一の入口**。

ControlDeck の knowledge/intake.py と同じ形: policy（守る資料か・ai_use・保存してよいか・根拠）を **ここで一度だけ** 決めて文書に付ける。後の段（索引・埋め込み・読み出し・配り）は
付いた値に従うだけで、判定し直さない。
- ``admit(shard, scope, policy, via)`` → ``Admission``。``write(admission, ...)`` が DB へ書く。``intake`` は 1 回で両方。
- **公開の分野**: 区分は public。守る資料（confidential）を言い張る入力は断る（金庫の分野へ入れる）。ai_use は指定どおり（既定 allowed）。
- **金庫の分野**: 区分は常に confidential・ai_use は local_only 以上（入力が prohibited ならそのまま）。Noesis の LLM には、ai_use に関わらず常に入らない（guard）。
- **規格など needs_policy の分野**: ControlDeck が判定した policy（store_fulltext・ai_use・basis）を **連携の鍵（via=link）で受け取り、その値に従う**。
  ライセンスの判定は Noesis ではしない（ControlDeck の standards_license が正）。policy が無い・session からの手書きは断る。保存が許されない（store_fulltext=false）文書は本文を書かない。
- ``shardstore.write_document``・``remove_document`` を呼んでよいのはこのファイルだけ（tests/test_knowledge_shards.py が入口の外からの書き込みをコードで検出する）。
- 分野の DB を開く道は pool.acquire（休止は 409・金庫でスコープ無しは 403）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from noesis import kg
from noesis.knowledge import pool, registry, shardstore
from noesis.knowledge.registry import ShardError

TITLE_MAX, ABSTRACT_MAX, BODY_MAX, CHUNK_MAX, CHUNKS_MAX, META_MAX = 400, 6000, 5_000_000, 8000, 5000, 8000
_GENERIC_IDENT = re.compile(r"^[a-z][a-z0-9_]{1,19}:\S{1,300}$")
_MINT = object()
VIA = ("session", "link")


@dataclass(frozen=True)
class Admission:
    """入口の判定の結果。write だけがこれを受け取って DB へ書く。"""
    shard: str
    vault: bool
    sensitivity: str
    ai_use: str
    store_fulltext: bool
    basis: str
    decided_by: str
    decision: dict
    _mint: object = None

    def policy(self) -> dict:
        return {"vault": self.vault, "sensitivity": self.sensitivity, "ai_use": self.ai_use, "store_fulltext": self.store_fulltext, "basis": self.basis,
                "decided_by": self.decided_by, "decision": self.decision}


def _stricter(a: str, b: str) -> str:
    return kg.AI_USE[max(kg.AI_USE.index(a), kg.AI_USE.index(b))]


def admit(shard_id: str, scope: pool.Scope, policy: dict | None = None, *, via: str = "session") -> Admission:
    """書いてよいか・守るか・保存と AI 利用の範囲を決める（同期）。"""
    if via not in VIA:
        raise ShardError("書き込みの経路が正しくありません")
    sh = registry.get(shard_id)
    if sh.vault and not scope.vault:
        raise ShardError("守る資料の分野へ書くには、本人のログインか連携の鍵（vault）が要ります", 403)
    if sh.state == "dormant":
        raise ShardError("その分野は休止中です。設定の「知識の分野」で状態を切り替えてください", 409)
    given = dict(policy or {})
    ai_use = given.get("ai_use")
    if ai_use is not None and ai_use not in kg.AI_USE:
        raise ShardError("ai_use は allowed・local_only・prohibited のどれかです")
    store = given.get("store_fulltext", True)
    if not isinstance(store, bool):
        raise ShardError("store_fulltext は真偽で指定してください")
    basis = " ".join(str(given.get("basis") or "").split())[:300]
    decision = given.get("decision") if isinstance(given.get("decision"), dict) else {}
    decided_by = "noesis-intake"
    if sh.needs_policy:
        # ControlDeck が判定済みの policy を連携の鍵で渡す。Noesis では判定しない
        if via != "link" or policy is None or ai_use is None or "store_fulltext" not in given or not basis:
            raise ShardError(f"{sh.label}は ControlDeck の判定済みの policy（store_fulltext・ai_use・basis）を連携の鍵で渡す必要があります（Noesis 側では判定しません）")
        decided_by = "controldeck"
        if not sh.vault and ai_use != "allowed":
            raise ShardError(f"{sh.label}は公開の分野です。AI 利用が allowed と判定された文書だけを入れられます（規格の購入品などは金庫の standards へ）")
    if given.get("sensitivity") == "confidential" and not sh.vault:
        raise ShardError("守る資料（confidential）は金庫の分野（patents_vault・ideas_vault・standards など）へ入れてください")
    if given.get("sensitivity") not in (None, "public", "confidential"):
        raise ShardError("sensitivity は public か confidential です")
    if sh.vault:
        sens, use = "confidential", _stricter(ai_use or "local_only", "local_only")
    else:
        sens, use = "public", ai_use or "allowed"
    return Admission(sh.id, sh.vault, sens, use, store, basis, decided_by, decision, _MINT)


def _rec(adm: Admission, rec: dict) -> dict:
    raw = str(rec.get("ident") or "").strip()
    try:
        ident = kg.normalize_ident(raw)
    except ValueError:
        if not _GENERIC_IDENT.match(raw):
            raise ShardError("識別子の形が正しくありません（URL・DOI・arXiv・特許番号・規格番号、または 種類:識別子）") from None
        ident = raw
    kind = str(rec.get("kind") or "other")
    if kind not in kg.DOC_KINDS:
        raise ShardError("文書の種類が正しくありません")
    meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
    if len(json.dumps(meta, ensure_ascii=False)) > META_MAX:
        raise ShardError("meta が大きすぎます")
    return {"ident": ident, "kind": kind, "title": str(rec.get("title") or "")[:TITLE_MAX], "url": str(rec.get("url") or "")[:1000], "source": str(rec.get("source") or "")[:120],
            "published_at": str(rec.get("published_at") or "")[:32] or None, "version": str(rec.get("version") or "")[:64], "abstract": str(rec.get("abstract") or "")[:ABSTRACT_MAX],
            "meta": meta, "sensitivity": adm.sensitivity, "ai_use": adm.ai_use, "store_fulltext": adm.store_fulltext, "policy": adm.policy(), "basis": adm.basis}


def _chunks(adm: Admission, chunks: list | None, text_body: str | None) -> tuple[list[dict], str | None]:
    chunks = list(chunks or [])
    if len(chunks) > CHUNKS_MAX:
        raise ShardError("チャンクが多すぎます")
    out = []
    for c in chunks:
        if not isinstance(c, dict) or not isinstance(c.get("text"), str) or not c["text"].strip():
            raise ShardError("チャンクの形が正しくありません（text が要ります）")
        loc = c.get("locator") if isinstance(c.get("locator"), dict) else {}
        out.append({"text": c["text"][:CHUNK_MAX], "locator": loc})
    if text_body is not None and (not isinstance(text_body, str) or len(text_body) > BODY_MAX):
        raise ShardError("本文が大きすぎます")
    if not adm.store_fulltext:
        # 保存が許されない文書は題名などの断片（locator.kind=metadata）だけ。本文は書かない
        if text_body or any((c["locator"] or {}).get("kind") != "metadata" for c in out):
            raise ShardError("保存が許されない文書は、本文を書かず題名などの断片（locator.kind=metadata）だけを渡してください")
        text_body = None
    return out, text_body


def write(adm: Admission, scope: pool.Scope, rec: dict, *, body: str | None = None, chunks: list | None = None, vectors: list | None = None) -> dict:
    """判定済みの文書を DB へ書く（同期）。同じ内容の再送は何もしない（unchanged）。"""
    if not isinstance(adm, Admission) or adm._mint is not _MINT:  # noqa: SLF001
        raise ShardError("入口（intake.admit）の判定がありません")
    sh = registry.get(adm.shard)
    if sh.vault != adm.vault:      # 判定のあとで分野の性質が変わっていない（入れ物の偽造・取り違えの防止）
        raise ShardError("入口の判定と分野が合いません")
    record = _rec(adm, rec)
    cs, text_body = _chunks(adm, chunks, body)
    if vectors:
        if adm.ai_use == "prohibited":
            raise ShardError("ai_use が prohibited の文書には埋め込みを付けられません")
        if len(vectors) > CHUNKS_MAX:
            raise ShardError("埋め込みが多すぎます")
    try:
        with pool.acquire(adm.shard, scope, body=True) as (idx, bodyc):
            res = shardstore.write_document(idx, bodyc, record, text_body=text_body, chunks=cs, vectors=vectors)
    except ValueError as exc:
        raise ShardError(str(exc)) from None
    return {**res, "shard": adm.shard, "ident": record["ident"], "policy": adm.policy()}


def intake(shard_id: str, scope: pool.Scope, rec: dict, *, policy: dict | None = None, via: str = "session", **kwargs) -> dict:
    return write(admit(shard_id, scope, policy, via=via), scope, rec, **kwargs)


def remove(shard_id: str, scope: pool.Scope, doc_id: int) -> dict:
    """文書を消す（墓標を残す）。金庫は scope が要る・休止は 409。"""
    sh = registry.get(shard_id)
    if sh.vault and not scope.vault:
        raise ShardError("守る資料の分野の文書を消すには、本人のログインか連携の鍵（vault）が要ります", 403)
    with pool.acquire(shard_id, scope, body=True) as (idx, bodyc):
        if not shardstore.remove_document(idx, bodyc, int(doc_id)):
            raise ShardError("その文書はありません", 404)
    return {"ok": True, "shard": shard_id, "id": int(doc_id)}


def remove_prefix(shard_id: str, scope: pool.Scope, prefix: str, limit: int) -> int:
    """識別子が prefix で始まる文書を、小さい id から limit 件まで消す（墓標を残す）。消した数を返す（0 なら終わり）。大量の取り除き（source_purge）の 1 回分。
    消した後にもう一度呼ぶと続きから消す＝途中で止まっても同じ呼び方で再開できる（冪等）。金庫は scope が要る・休止は 409。"""
    if not prefix:
        raise ShardError("識別子の前方一致が空です")
    sh = registry.get(shard_id)
    if sh.vault and not scope.vault:
        raise ShardError("守る資料の分野の文書を消すには、本人のログインか連携の鍵（vault）が要ります", 403)
    with pool.acquire(shard_id, scope, body=True) as (idx, bodyc):
        return shardstore.remove_many(idx, bodyc, shardstore.prefix_ids(idx, prefix, limit))


def count_prefix(shard_id: str, scope: pool.Scope, prefix: str) -> dict:
    """識別子が prefix で始まる文書の数など（読むだけ。remove_prefix の見積り）。"""
    with pool.acquire(shard_id, scope, body=False) as (idx, _b):
        return shardstore.prefix_counts(idx, prefix)
