"""目的: 検索の読み取りを速くした直し（部分一致を 1 回のなめにまとめる・題の候補を doc_fts で絞る・区分の索引を使わせない・名前引きは件数を数えない）で、
返す物と順が変わらないこと。
根拠: 2026-12-25 の高速化（種の検索が中央値 180ms・最大 420ms。語ごとの全件なめと、sensitivity の索引から全部の公開文書をなめる計画が原因）。
"""
from __future__ import annotations

from sqlalchemy import event

from noesis import db as news_db
from noesis import docstore, entities, rcache, retrieval
from noesis.db import Document, Entity

NEW = {"url": "https://example.com/x", "source": "試験", "ai_use": "allowed"}


def _ent(db, name: str, count: int) -> int:
    e = Entity(key=name.lower(), name=name, type="tech", sensitivity="public", article_count=count)
    db.add(e)
    db.flush()
    return e.id


def _doc(db, n: int, title: str, sens: str = "public") -> int:
    d = Document(kind="paper", ident=f"test:{n}", title=title, sensitivity=sens, **NEW)
    db.add(d)
    db.flush()
    return d.id


def test_partial_entity_match_takes_top_30_per_term_newest_id_on_tie(client):
    """目的: 物の部分一致は語ごとに記事の多い順（同じなら id の大きい順）の 30 件。根拠: 語ごとの ORDER BY … LIMIT 30 を 1 回のなめにまとめた直し。"""
    with news_db.session() as db:
        ids = [_ent(db, f"alpha{i}", 1) for i in range(35)]
        big = _ent(db, "alpha-big", 9)
        other = [_ent(db, f"bravo{i}", 1) for i in range(3)]
        db.commit()
        out = retrieval._entity_seeds(db, "alpha bravo", ["alpha", "bravo"], scopes=["public"], since=None, until=None, limit=100, budget=rcache.Budget(3000))
    got = {r["id"] for r in out}
    assert got == {big, *ids[-29:], *other}


def test_title_match_keeps_like_semantics_for_long_and_short_terms_and_scopes(client):
    """目的: 題の部分一致は、3 文字以上の語（doc_fts で候補を絞る）でも 2 文字の語（絞らない）でも同じ結果。区分の外の文書は出ない。根拠: 題の全件なめを候補の絞り込みに替えた直し。"""
    with news_db.session() as db:
        a = _doc(db, 1, "Transformer の量子化")
        b = _doc(db, 2, "量子コンピュータの誤り訂正")
        c = _doc(db, 3, "TRANSFORMERS in practice")
        hidden = _doc(db, 4, "transformer secret", sens="confidential")
        db.commit()
        assert docstore.title_candidates(db, ["transformer"]) is not None and docstore.title_candidates(db, ["量子", "transformer"]) is None
        kw = dict(scopes=["public"], doc_kinds=["paper"], since=None, until=None, limit=10)
        for terms, want in ((["transformer"], {a, c}), (["量子"], {a, b}), (["量子化", "誤り訂正"], {a, b})):
            out = retrieval._doc_seeds(db, "", terms, budget=rcache.Budget(3000), **kw)
            assert {r["id"] for r in out} == want and hidden not in {r["id"] for r in out}
        assert [d.id for d in docstore.search(db, "量子")] == [b, a]      # 2 文字は LIKE・新しい順


def test_lookup_does_not_count_all_matches(client):
    """目的: 名前引きは、当たりの件数を数える全件なめをしない（返す物は同じ）。根拠: /things/lookup が毎回 76ms（同じ条件を 2 回なめていた）。"""
    with news_db.session() as db:
        for i in range(8):
            _ent(db, f"carbon{i}", i)
        db.commit()
        seen: list[str] = []
        engine = db.get_bind()

        def hook(conn, cursor, statement, *args):
            seen.append(statement)

        full = entities.list_entities(db, q="carbon", limit=5)
        event.listen(engine, "before_cursor_execute", hook)
        try:
            light = entities.list_entities(db, q="carbon", limit=5, with_total=False)
        finally:
            event.remove(engine, "before_cursor_execute", hook)
    assert light["items"] == full["items"] and full["total"] == 8
    assert seen and not any("count(*)" in s.lower() for s in seen)
