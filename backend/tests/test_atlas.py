"""目的: Knowledge Atlas の Noesis 側（概念の入口）を確かめる。①連携の鍵（ControlDeck）だけが読み書きできる ②分野 12 → 小分野の木（件数つき・NDC の記号は書き手が無い読み取りだけ）
  ③概念との結び: 引用がチャンクの原文にあるときだけ受ける・冪等・engineering と software の文書だけ・日英の別名 ④概念の札・名前引き ⑤鍵の範囲（金庫の文書から来た根拠は件数にも入れない）
  ⑥古い DB への移行・repl_log ⑦廃止した NDL の部品（books 分野・atlas.* の仕事・消した API）が戻らない・古い設定が残っても起動が落ちない。
根拠: 2026-12-13 利用者「国会図書館関係のコードは不要」で NDL 専用の部分（本・段・優先・選別・ページ・需要・項目・取得・取り除き）を削除した。残したのは ControlDeck の simbench・simrefs が
  engineering・software の文書を概念へ結ぶのに使う部分（POST /atlas/mentions・GET /atlas/concepts/lookup・POST /atlas/concepts/bulk・概念の札・taxonomy）。AGENTS.md（連携の鍵・秘密）。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from noesis import atlas, auth, db as news_db, jobs
from noesis.db import DocClass, Entity, EntityAlias, KnowledgeMention
from noesis.knowledge import intake, pool, registry

A = "/api/v1/atlas"
CHUNKS = ["第一章 變壓器の原理 変圧器は電圧を変える機器である。", "鐵心のある場合 磁束が通る。"]


@pytest.fixture(autouse=True)
def _clean(isolated_data):
    pool.close_all()
    yield
    pool.close_all()


def doc(ident: str, shard: str = "engineering", kind: str = "benchmark") -> str:
    intake.intake(shard, pool.Scope(False), {"ident": ident, "kind": kind, "title": "見本の文書", "meta": {}}, body="".join(CHUNKS), chunks=[{"text": t} for t in CHUNKS])
    return ident


def cd(client) -> TestClient:
    c = TestClient(client.app)
    c.headers.update({"Authorization": "Bearer " + auth.create_token(1, "cd", scope="link", sens="public")["token"]})
    return c


def vault_client(client) -> TestClient:
    c = TestClient(client.app)
    c.headers.update({"Authorization": "Bearer " + auth.create_token(1, "cdv", scope="link", sens="public,confidential,vault")["token"]})
    return c


def mention(ident: str, quote: str, name: str = "変圧器", **kw) -> dict:
    return {"doc_ident": ident, "chunk_ord": kw.pop("chunk_ord", 0), "concept": name, "role": kw.pop("role", "defines"), "quote": quote, "confidence": 0.9, **kw}


def post(c, rows, shard="engineering", version="t"):
    return c.post(f"{A}/mentions", json={"shard": shard, "version": version, "mentions": rows})


# ---- ① 権限 ----

def test_only_link_token_can_use_atlas_api(client):
    """連携の鍵（scope=link）だけ。未ログイン・管理者の session・読み取りのトークンは入れない。"""
    anon = TestClient(client.app)
    read = TestClient(client.app)
    read.headers.update({"Authorization": "Bearer " + auth.create_token(1, "r", scope="read")["token"]})
    paths = [("GET", f"{A}/taxonomy"), ("GET", f"{A}/suggest?q=a"), ("GET", f"{A}/concepts/1"), ("GET", f"{A}/concepts/lookup?name=a"), ("POST", f"{A}/mentions"), ("POST", f"{A}/concepts/bulk")]
    for who in (anon, read):
        for method, path in paths:
            assert who.request(method, path, json={} if method == "POST" else None).status_code in (401, 403), (method, path)
    assert client.get(f"{A}/taxonomy").status_code in (401, 403)      # session の管理者でも
    assert cd(client).get(f"{A}/taxonomy").status_code == 200


# ---- ② 体系 ----

def test_taxonomy_is_two_level_with_counts(client):
    """分野 12・小分野 84（parent_id）。件数は分類された文書（docs）と結ばれた概念（concepts）。名前と説明は自分たちの言葉。
    NDC の記号の行は書き手が無くなった（NDL の削除）ので空。"""
    c = cd(client)
    t = c.get(f"{A}/taxonomy?scheme=field").json()
    top = {n["code"]: n for n in t["nodes"]}
    assert len(top) == 12 and sum(len(n["children"]) for n in top.values()) == 84
    assert all("books" not in n and "readable" not in n for n in top.values())
    assert {c_["parent_id"] for c_ in top["electrical"]["children"]} == {top["electrical"]["id"]}
    for f in atlas.FIELDS:
        assert f["label"] and f["desc"] and "日本十進分類" not in f["desc"]
    assert c.get(f"{A}/taxonomy?scheme=bad").status_code == 422
    assert c.get(f"{A}/taxonomy?scheme=ndc").json()["nodes"] == []
    ident = doc("simbench:x1")
    assert post(c, [mention(ident, "第一章 變壓器の原理")]).json()["created"] == 1
    with news_db.session() as db:
        db.add(DocClass(shard="engineering", doc_ident=ident, scheme="field", code="electrical", basis="inferred"))
        db.commit()
    el = {n["code"]: n for n in c.get(f"{A}/taxonomy").json()["nodes"]}["electrical"]
    assert el["docs"] == 1 and el["concepts"] == 1


# ---- ③ 概念との結び ----

def test_mentions_require_verbatim_quote_and_are_idempotent(client):
    """quote が該当チャンクの原文にそのまま（空白を除いて）あるときだけ受ける。無ければ理由つきで断る。同じ行の再送は増えない。概念は type=concept の物になる。"""
    ident = doc("simbench:a")
    c = cd(client)
    good = mention(ident, "第一章 變壓器の原理")
    r = post(c, [good, mention(ident, "原文に無い文", name="嘘"), mention("simbench:404", "x"), {**good, "concept": "", "entity_id": None}], version="x1").json()
    assert r["created"] == 1 and [x["index"] for x in r["rejected"]] == [1, 2, 3]
    assert "原文" in r["rejected"][0]["reason"]
    again = post(c, [good], version="x1").json()
    assert again["created"] == 0 and again["updated"] == 1
    with news_db.session() as db:
        ent = db.scalar(select(Entity).where(Entity.type == "concept"))
        assert ent.name == "変圧器" and db.scalar(select(KnowledgeMention.version)) == "x1"
    assert post(c, [{**good, "role": "bogus"}], version="x1").status_code == 422


def test_mentions_link_engineering_and_software_docs_but_not_other_shards(client):
    """目的: 技術（engineering）のベンチマークと software の参照の実装の索引を、概念（entities）へ /atlas/mentions で結べる。ほかの分野（廃止した books を含む）は 422。shard は必須。
    根拠: ControlDeck docs/PLAN-sim-knowledge.md §6（S2）。第二の脳は 1 つの検索と概念の網で引く（別の置き場を作らない）。"""
    c = cd(client)
    a = doc("simbench:fluid-x")
    b = doc("simref:o/r:a.c", shard="software", kind="code_ref")
    assert post(c, [mention(a, "第一章 變壓器の原理", name="抗力係数")]).json()["created"] == 1
    assert post(c, [mention(b, "鐵心のある場合", name="抗力係数", chunk_ord=1)], shard="software").json()["created"] == 1
    assert post(c, [mention(a, "第一章 變壓器の原理", name="抗力係数")]).json() | {} == {"created": 0, "updated": 1, "rejected": []}      # 冪等
    assert post(c, [mention("simbench:nothing", "x", name="抗力係数")]).json()["rejected"][0]["index"] == 0
    for shard in ("papers", "books"):
        assert post(c, [mention(a, "第一章 變壓器の原理")], shard=shard).status_code == 422
    assert c.post(f"{A}/mentions", json={"version": "t", "mentions": [mention(a, "第一章 變壓器の原理")]}).status_code == 422      # shard は必須（既定の books は無い）
    with news_db.session() as db:
        eid = db.scalar(select(Entity.id).where(Entity.type == "concept"))      # 2 つの言及が同じ 1 つの概念へ
        assert db.scalar(select(Entity.id).where(Entity.type == "concept").offset(1)) is None
    card = c.get(f"{A}/concepts/{eid}").json()
    assert card["docs"] == 2 and {m["shard"] for m in card["mentions"]} == {"engineering", "software"}
    assert set(card) >= {"id", "name", "aliases", "parents", "children", "related", "wiki", "mentions"} and not ({"claims", "book_list", "timeline", "books"} & set(card))


def test_mentions_aliases_join_ja_en_names_into_one_concept(client):
    """目的: 言及の aliases（日英の対訳）で、日本語の名前と英語の名前が 1 つの概念にそろう。名前で見つからなければ別名で既存の概念を探し、無い別名は EntityAlias に足す。
    根拠: 日英が別の概念に割れると第二の脳の網が割れる（PLAN-sim-knowledge §7）。"""
    ident = doc("simbench:b")
    c = cd(client)
    assert post(c, [mention(ident, "第一章 變壓器の原理", name="sensorless control")]).json()["created"] == 1      # 英語名が先にあった
    r = post(c, [{**mention(ident, "第一章 變壓器の原理", name="センサレス制御"), "aliases": ["sensorless control", "センサレス運転"]}]).json()
    assert r["created"] == 0 and r["updated"] == 1      # 別名で既存の概念へ寄る（同じ概念なので同じ行）
    with news_db.session() as db:
        ents = list(db.scalars(select(Entity).where(Entity.type == "concept")))
        assert len(ents) == 1 and ents[0].name == "sensorless control"
        assert {a.alias for a in db.scalars(select(EntityAlias).where(EntityAlias.entity_id == ents[0].id))} == {"センサレス制御", "センサレス運転"}
        assert len(list(db.scalars(select(KnowledgeMention)))) == 1
    row = {**mention(ident, "第一章 變壓器の原理", name="磁束観測器"), "aliases": ["flux observer"]}      # 新しい名前は作り、対訳を別名に持つ。再送しても増えない
    assert post(c, [row]).json()["created"] == 1 and post(c, [row]).json()["created"] == 0
    with news_db.session() as db:
        assert len(list(db.scalars(select(Entity).where(Entity.type == "concept")))) == 2
        eid = db.scalar(select(Entity.id).where(Entity.name == "磁束観測器"))
    assert post(c, [{**mention(ident, "第一章 變壓器の原理", name=""), "entity_id": eid, "role": "example", "aliases": ["磁束オブザーバ"]}]).json()["created"] == 1
    with news_db.session() as db:
        assert "磁束オブザーバ" in {a.alias for a in db.scalars(select(EntityAlias).where(EntityAlias.entity_id == eid))}
    assert post(c, [{**row, "aliases": ["a"] * 21}]).status_code == 422      # 別名は 20 まで


# ---- ④ 概念の札・名前引き ----

def test_concept_card_and_suggest(client):
    a, b = doc("simbench:c1"), doc("simbench:c2")
    c = cd(client)
    for ident in (a, b):
        assert post(c, [mention(ident, "第一章 變壓器の原理")], version="v1").json()["created"] == 1
    with news_db.session() as db:
        eid = db.scalar(select(Entity.id).where(Entity.type == "concept"))
    card = c.get(f"{A}/concepts/{eid}").json()
    assert card["name"] == "変圧器" and card["docs"] == 2 and card["mentions"][0]["quote"].startswith("第一章") and card["wiki"] is None
    sg = c.get(f"{A}/suggest?q=變壓器").json()      # 新旧字体を寄せて引く（概念の名前は新字体で入っている）
    assert [x["id"] for x in sg["concepts"]] == [eid] and sg["concepts"][0]["docs"] == 2
    assert c.get(f"{A}/suggest?q=").json() == {"concepts": []}
    assert c.get(f"{A}/concepts/99999").status_code == 404
    assert [m["name"] for m in c.get(f"{A}/concepts/lookup?name=変圧器").json()["matches"]] == ["変圧器"]      # 名前引き（辞書の ControlDeck の simbench が使う口）
    for gone in (f"{A}/books", f"{A}/progress", f"{A}/status", f"{A}/concepts/{eid}/books", "/api/v1/knowledge/books/1/page/1"):
        assert c.get(gone).status_code in (404, 405), gone      # 削除した NDL 専用の API は戻っていない
    assert c.post("/api/v1/knowledge/demand", json={"idents": ["x"]}).status_code in (404, 405)
    assert c.post(f"{A}/classes", json={}).status_code in (404, 405)


# ---- ⑤ 鍵の範囲（金庫の文書から来た根拠）----

def seed_concepts(client):
    """公開の文書だけに結ばれた概念「変圧器」と、金庫の文書から来た根拠も 1 件ある概念「機密の手法」（物も confidential）を作る。"""
    ident = doc("simbench:v1")
    post(cd(client), [mention(ident, "第一章 變壓器の原理")], version="v")
    from noesis.extract import normalize_key

    with news_db.session() as db:
        pub = db.query(Entity).filter_by(name="変圧器").one()
        sec = Entity(key=normalize_key("機密の手法"), name="機密の手法", type="concept", sensitivity="confidential", ai_use="local_only")
        db.add(sec)
        db.flush()
        db.add(KnowledgeMention(shard="engineering", doc_ident=ident, chunk_ord=1, entity_id=pub.id, role="mention", quote="秘", sensitivity="confidential", ai_use="local_only", created="x"))
        db.add(KnowledgeMention(shard="engineering", doc_ident=ident, chunk_ord=0, entity_id=sec.id, role="mention", quote="秘", sensitivity="confidential", ai_use="local_only", created="x"))
        db.add(DocClass(shard="engineering", doc_ident=ident, scheme="field", code="electrical", basis="inferred"))
        db.commit()
        return pub.id, sec.id


def test_atlas_reads_are_scoped_by_token_and_hide_vault_evidence(client):
    """範囲の外（金庫）の文書から来た根拠は、概念の札・分野の概念・提案・分野の木のどこにも、件数にも入れない。金庫の概念は存在も出さない（404）。
    include_vault=true は、vault を許した連携の鍵だけ（無ければ 403）。許した鍵が明示すれば見える。"""
    pub, sec = seed_concepts(client)
    c, v = cd(client), vault_client(client)
    card = c.get(f"{A}/concepts/{pub}").json()
    assert card["docs"] == 1 and len(card["mentions"]) == 1 and all(m["quote"] != "秘" for m in card["mentions"]) and c.get(f"{A}/concepts/{sec}").status_code == 404
    assert [x["name"] for x in c.get(f"{A}/fields/electrical/concepts").json()["concepts"]] == ["変圧器"]
    assert [x["name"] for x in c.get(f"{A}/suggest?q=機密").json()["concepts"]] == []
    assert {n["code"]: n for n in c.get(f"{A}/taxonomy").json()["nodes"]}["electrical"]["concepts"] == 1
    assert c.get(f"{A}/concepts/{pub}?include_vault=true").status_code == 403
    assert len(v.get(f"{A}/concepts/{pub}").json()["mentions"]) == 1
    assert len(v.get(f"{A}/concepts/{pub}?include_vault=true").json()["mentions"]) == 2
    assert v.get(f"{A}/concepts/{sec}?include_vault=true").json()["name"] == "機密の手法"
    assert sorted(x["name"] for x in v.get(f"{A}/fields/electrical/concepts?include_vault=true").json()["concepts"]) == ["変圧器", "機密の手法"]
    assert [x["name"] for x in v.get(f"{A}/suggest?q=機密&include_vault=true").json()["concepts"]] == ["機密の手法"]
    assert {n["code"]: n for n in v.get(f"{A}/taxonomy?include_vault=true").json()["nodes"]}["electrical"]["concepts"] == 2


def test_mentions_inherit_document_policy_and_keep_quote_modern(client, monkeypatch):
    """書き戻しのとき、元の文書の方針（sensitivity・ai_use）を mentions へ引き継ぐ（概念を新しく作れば、その物も同じ区分）。公開の文書に出た物は公開に戻る。quote_modern は任意で、照合は quote と原文。"""
    ident = doc("simbench:p1")
    c = cd(client)
    row = mention(ident, "第一章 變壓器の原理", quote_modern="第一章 変圧器の原理")
    assert post(c, [row]).json()["created"] == 1
    assert post(c, [{**row, "quote_modern": "全然違う現代語", "concept": "変圧器の原理"}]).json()["created"] == 1      # 現代語の引用が原文に無くても quote が原文にあれば受ける
    assert post(c, [{**row, "quote": "現代語だけの文", "concept": "別"}]).json()["rejected"]
    with news_db.session() as db:
        rows = db.scalars(select(KnowledgeMention).order_by(KnowledgeMention.id)).all()
        assert [r.quote_modern for r in rows] == ["第一章 変圧器の原理", "全然違う現代語"] and {(r.sensitivity, r.ai_use) for r in rows} == {("public", "allowed")}
    with monkeypatch.context() as m:
        m.setattr(atlas, "_doc_policies", lambda shard, idents: {i: ("confidential", "local_only") for i in idents})
        assert post(c, [{**row, "chunk_ord": 1, "quote": "鐵心のある場合", "role": "mention", "concept": "金庫から来た概念"}]).json()["created"] == 1
        with news_db.session() as db:
            sec = db.scalar(select(Entity).where(Entity.name == "金庫から来た概念"))
            assert (sec.sensitivity, sec.ai_use) == ("confidential", "local_only")
            assert db.scalar(select(Entity.sensitivity).where(Entity.name == "変圧器")) == "public"
    with news_db.session() as db:
        eid = db.scalar(select(Entity.id).where(Entity.name == "変圧器"))
    card = c.get(f"{A}/concepts/{eid}").json()
    assert card["docs"] == 1 and len(card["mentions"]) == 1 and card["mentions"][0]["quote_modern"] == "第一章 変圧器の原理"


# ---- ⑥ 移行・同期 ----

def test_old_db_gets_jobs_target_column_and_tables_are_replicated(isolated_data):
    """古い DB（jobs.target が無い）を開くと列が足される。taxonomy・doc_classes・knowledge_mentions は repl_log の対象（trigger がある）。jobs は同期しない（機械ごと）。
    消した knowledge_demand が古い DB に残っていても開ける（表を落とす移行は足さない）。"""
    news_db.engine()
    with news_db.engine().begin() as conn:
        conn.exec_driver_sql("ALTER TABLE jobs DROP COLUMN target")
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS knowledge_demand (shard VARCHAR(32), doc_ident VARCHAR(300), hits INTEGER, PRIMARY KEY (shard, doc_ident))")
    news_db.forget_engines()
    eng = news_db.engine()
    with eng.connect() as conn:
        assert "target" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        trig = {r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    for t in ("taxonomy", "doc_classes", "knowledge_mentions"):
        assert {f"trg_repl_{t}_i", f"trg_repl_{t}_u", f"trg_repl_{t}_d"} <= trig, t
    assert "trg_repl_jobs_i" not in trig


def test_taxonomy_changes_reach_repl_log(isolated_data):
    from noesis import replication

    with news_db.session() as db:
        atlas.ensure_fields(db)
        assert atlas.ensure_fields(db) == 0      # 冪等
        db.commit()
    con = replication.ro()
    try:
        n = con.execute("SELECT COUNT(*) FROM repl_log WHERE tbl = 'taxonomy'").fetchone()[0]
    finally:
        con.close()
    assert n == 96      # 分野 12 + 小分野 84


def test_mentions_table_is_sensitivity_scoped_for_replication(isolated_data):
    """knowledge_mentions は区分つきの表として同期する（許されない写しへ金庫の根拠を渡さない）。古い DB にも列が足される。"""
    from noesis import replication

    assert "knowledge_mentions" in replication.SENS_TABLES
    with news_db.engine().begin() as conn:
        conn.exec_driver_sql("ALTER TABLE knowledge_mentions DROP COLUMN sensitivity")
        conn.exec_driver_sql("ALTER TABLE knowledge_mentions DROP COLUMN quote_modern")
    news_db.forget_engines()
    with news_db.engine().connect() as conn:
        cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(knowledge_mentions)")}
    assert {"sensitivity", "ai_use", "quote_modern"} <= cols


# ---- ⑦ 廃止した NDL の部品 ----

def test_retired_books_shard_and_atlas_jobs_do_not_come_back(isolated_data):
    """目的: 分野 books は BUILTIN に無く、設定（shards.json）に books の行（limits・usage・state）が残っていても一覧・起動が落ちず分野として現れない。作り直しも断る。
    atlas.* の仕事の種類は借りられない（kinds に atlas.* を指定すると ValueError）。ControlDeck が古い版のまま借りに来ても、何も作らず何も書かない。
    根拠: 12/13 の削除。本番の shards.json には quota.measure が書いた books の usage が残っている。"""
    root = registry.root()
    (root / "shards.json").write_text(json.dumps({"shards": {"books": {"state": "dormant", "limits": {"db_mb": 1}, "usage": {"db_bytes": 5}}, "economy": {"state": "dormant"}}}), "utf-8")
    ids = set(registry.load())
    assert "books" not in ids and registry.get("economy").state == "dormant"
    with pytest.raises(registry.ShardError):
        registry.get("books")
    with pytest.raises(registry.ShardError):
        registry.add("books", "図書")
    for kind in ("atlas.triage", "atlas.p2", "atlas.p3", "atlas.p4", "atlas.p5"):
        with pytest.raises(ValueError):
            jobs.claim(1, [kind], 5, 60)
    assert not hasattr(jobs, "ATLAS_KINDS")
    from noesis import connectors

    assert not [c for c in connectors.SPECS if c.startswith("ndl_")]
    cfg = {"connectors": {"ndl_catalog": {"enabled": True, "settings": {"month": "202602"}}, "ndl_text": {"enabled": True}}}      # 古い connectors.json に NDL の行が残っていても読める
    assert "ndl_catalog" not in connectors.normalize(cfg)["connectors"]
