"""正本と写しの同期（段 R1）の単体の試験: trigger・圧縮・墓標・複合キー・ページ・許されない区分・取り込みの冪等と衝突・差し替えの途中からの復帰。

目的: ①同期する全部の表の変更が漏れず repl_log に残る（記事の経路を選ばない） ②同じ行は 1 行に圧縮され、消した行は墓標になり、期限切れで floor が上がる
③機密の行は中身を出さない（別名・引用など参照する側も） ④写しの取り込みは冪等で、解けない衝突はページごと戻る ⑤差し替えの途中で止まっても前か次の状態になる。
根拠: docs/REPLICATION.md 3・4 章、2026-12-01 利用者の方針「堅牢性を保って」（どの時点で止まっても半端を残さない）。2 台の本物の通信は test_replication_duo.py。
外への通信・LLM は全部模擬（この試験は通信しない）。
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

import pytest

from noesis import db as news_db
from noesis import replica, replication, sources, store, writer
from noesis.db import Entity, EntityAlias, NewsItem, Relationship


@pytest.fixture()
def conn(isolated_data):
    news_db.engine()
    con = replication.ro()
    yield con
    con.close()


def _items(n: int, start: int = 0) -> list[dict]:
    now = datetime.now(timezone.utc)
    return [sources.make_item(kind="news", source="s", source_key="s", title=f"記事{start + i}", url=f"https://n.example.test/{start + i}", summary="要約", image=None, published=now) for i in range(n)]


def _log(rows: str = "tbl, pk, op") -> list[tuple]:
    con = replication.ro()
    try:
        return [tuple(r) for r in con.execute(f"SELECT {rows} FROM repl_log WHERE tbl <> '_origin' ORDER BY seq")]
    finally:
        con.close()


def test_every_sync_table_has_three_triggers_and_excluded_tables_have_none(isolated_data):
    with news_db.engine().connect() as c:
        tabs = replication.sync_tables(replication.q_sqlalchemy(c))
        trig = {r[0] for r in c.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
        names = {r[0] for r in c.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert len(tabs) >= 50      # 設計 2 章の「54 表」の桁（表を足したら自動で増える）
    for name in tabs:
        assert {f"trg_repl_{name}_{k}" for k in "iud"} <= trig, name
    for ex in ("change_log", "repl_log", "repl_meta", "repl_docs", "jobs", "news_tr_cache", "sqlite_sequence", "news_fts_word", "news_fts_tri_data", "doc_fts", "claim_fts_word_idx"):
        assert ex not in tabs
        assert not any(t.startswith(f"trg_repl_{ex}_") for t in trig)
    assert names >= {"repl_log", "repl_meta", "repl_docs"}


def test_unsynced_tables_added_later_are_recognised_by_older_versions(isolated_data):
    """目的: 起動できずに前の版へ自動で戻ったとき、あとから足した「同期しない表」を前の版が同期の対象と数えない（数えると相手は「手元に無い表」で全部の取り直しを繰り返す）。
    根拠: 2026-12-25、出来事の鍵の表を足した版と 0.2.36 を同じ写しで行き来させて見つけた。0.2.36 が名前で分かるのは下の一覧と、名前の fts と、仮想表の影の表。"""
    known = {"change_log", "repl_log", "repl_meta", "repl_docs", "repl_applied_ops", "jobs", "news_tr_cache", "sqlite_sequence"}      # 0.2.36 の EXCLUDE。増やさない
    with news_db.engine().connect() as c:
        tabs = replication.sync_tables(replication.q_sqlalchemy(c))
        names = {r[0] for r in c.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    hidden = {n for n in names - set(tabs) if n not in known and not n.startswith("sqlite_")}
    assert "event_fts_keys" in hidden
    assert [n for n in sorted(hidden) if "fts" not in n.split("_") and n not in replication.LOCAL_NOW] == []      # LOCAL_NOW は前の版も持つ表なので、届いても取り直しにならない


def test_rows_of_tables_now_built_locally_are_skipped(isolated_data):
    """目的: 前の版の正本が、いまは機械ごとに作る表（語の集計）の行を配ってきても、取り直しにせず読み飛ばす（前の版の正本 × 新しい版の写しの間）。
    根拠: 2026-12-25。語の集計を同期から外した。更新は写しが先なので、この組み合わせは必ず起きる。"""
    news_db.engine()
    pk = ["h", "2026-12-25 10", "qwen", "news", "en", ""]
    row = dict(zip(("grain", "t", "term", "kind", "lang", "channel"), pk)) | {"n": 1, "indep": 1, "label": "Qwen"}
    rows = [{"seq": 5, "tbl": "ana_topic", "pk": pk, "op": "upsert", "row": row}, {"seq": 6, "tbl": "ana_topic_src", "pk": ["x"], "op": "delete", "row": None}]
    assert replica.apply_rows(rows, 6)["applied"] == 0 and replica.applied_seq() == 6


def test_insert_update_delete_compress_to_one_row_and_leave_a_tombstone(isolated_data):
    with news_db.session() as db:
        store.upsert_items(db, _items(2))
        db.commit()
        ids = [r.id for r in db.query(NewsItem).order_by(NewsItem.id)]
    rows = {(t, pk): op for t, pk, op in _log() if t == "news_items"}
    assert rows == {("news_items", json.dumps([ids[0]])): "upsert", ("news_items", json.dumps([ids[1]])): "upsert"}
    seq1 = {pk: s for s, pk in _log("seq, pk")}
    with news_db.session() as db:      # 同じ行を何度更新しても 1 行（seq は最新へ進む）
        for _ in range(3):
            db.query(NewsItem).filter(NewsItem.id == ids[0]).update({"title": "変えた"})
            db.commit()
    log = [r for r in _log("seq, tbl, pk, op") if r[1] == "news_items" and r[2] == json.dumps([ids[0]])]
    assert len(log) == 1 and log[0][0] > seq1[json.dumps([ids[0]])]
    with news_db.session() as db:
        db.query(NewsItem).filter(NewsItem.id == ids[1]).delete()
        db.commit()
    assert [r for r in _log() if r[0] == "news_items" and r[1] == json.dumps([ids[1]])] == [("news_items", json.dumps([ids[1]]), "delete")]


def test_composite_and_no_rowid_keys_are_json_arrays(isolated_data):
    with news_db.session() as db:
        e = Entity(key="k1", name="物", type="software")
        db.add(e)
        db.flush()
        db.commit()
        eid = e.id
    with news_db.engine().begin() as c:
        c.exec_driver_sql("INSERT INTO entity_usage_daily (day, entity_id, kind, n) VALUES ('2026-01-01', ?, 'chat', 3)", (eid,))
        c.exec_driver_sql("INSERT INTO news_tr_cache (h, ja, at) VALUES ('h', 't', '2026-01-01')")      # 同期しない表は記録しない
    log = _log()
    assert ("entity_usage_daily", json.dumps(["2026-01-01", eid, "chat"], separators=(",", ":")), "upsert") in log
    assert not any(t == "news_tr_cache" for t, _, _ in log)


def test_tombstone_expiry_raises_floor_and_asks_for_reset(isolated_data):
    with news_db.session() as db:
        store.upsert_items(db, _items(3))
        db.commit()
        victim = db.query(NewsItem).first().id
        db.query(NewsItem).filter(NewsItem.id == victim).delete()
        db.commit()
    replication.ensure_primary()
    page = replication.changes(1, 100, frozenset({"public"}))
    assert not page["reset"] and any(r["op"] == "delete" and r["pk"] == [victim] for r in page["rows"])
    with news_db.engine().begin() as c:
        c.exec_driver_sql("UPDATE repl_log SET at = '2000-01-01T00:00:00Z' WHERE op = 'delete'")
    with news_db.session() as db:
        assert replication.trim(db) >= 1
        db.commit()
    stale = replication.changes(1, 100, frozenset({"public"}))
    assert stale["reset"] is True and stale["rows"] == []      # 墓標が消えた後の since は全部の取り直し
    assert replication.changes(0, 100, frozenset({"public"}))["reset"] is True      # since=0 は基準が無い
    latest = replication.status()["latest"]
    assert replication.changes(latest + 5, 10, frozenset({"public"}))["reset"] is True      # 正本が作り直された（since が最新より大きい）
    assert replication.changes(latest, 10, frozenset({"public"}))["reset"] is False


def test_pages_cover_everything_in_order_without_gap(isolated_data):
    with news_db.session() as db:
        store.upsert_items(db, _items(25))
        db.commit()
    replication.ensure_primary()
    since, got = replication.status()["floor"], []
    pages = 0
    while True:
        p = replication.changes(since, 10, frozenset({"public"}))
        got += [r["seq"] for r in p["rows"]]
        since = p["until"]
        pages += 1
        if not p["has_more"]:
            break
    assert pages >= 3 and got == sorted(got) and len(got) == len(set(got))
    assert since == replication.status()["latest"]
    assert replication.changes(since, 10, frozenset({"public"}))["rows"] == []


def test_confidential_rows_and_everything_that_refers_to_them_are_not_given(isolated_data):
    with news_db.session() as db:
        pub = Entity(key="pub", name="公開の物", type="software")
        sec = Entity(key="sec", name="秘密の物", type="software", sensitivity="confidential")
        db.add_all([pub, sec])
        db.flush()
        db.add_all([EntityAlias(entity_id=sec.id, alias="秘密の別名"), EntityAlias(entity_id=pub.id, alias="公開の別名"),
                    Relationship(subject_id=pub.id, object_id=sec.id, type="uses", status="extracted", confidence=0.9)])
        db.commit()
        sec_id = sec.id
    replication.ensure_primary()
    public = replication.changes(replication.status()["floor"], 500, frozenset({"public"}))
    text_ = json.dumps(public, ensure_ascii=False)
    assert "秘密の物" not in text_ and "秘密の別名" not in text_ and "公開の別名" in text_
    assert any(r["tbl"] == "entities" and r["pk"] == [sec_id] and r["op"] == "delete" for r in public["rows"])      # 古い写しがあっても消える
    assert not any(r["tbl"] == "relationships" and r["op"] == "upsert" for r in public["rows"])      # 機密の物を指す辺も出さない
    full = replication.changes(replication.status()["floor"], 500, frozenset({"public", "confidential"}))
    assert "秘密の物" in json.dumps(full, ensure_ascii=False)


def test_snapshot_is_consistent_filtered_and_counted(isolated_data):
    with news_db.session() as db:
        store.upsert_items(db, _items(5))
        db.add_all([Entity(key="pub", name="公開", type="software"), Entity(key="sec", name="秘密", type="software", sensitivity="confidential")])
        db.commit()
    snap = replication.build_snapshot(frozenset({"public"}))
    try:
        con = sqlite3.connect(snap["path"])
        assert con.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert [r[0] for r in con.execute("SELECT name FROM entities ORDER BY id")] == ["公開"]
        assert snap["counts"]["news_items"] == 5 and snap["counts"]["entities"] == 1
        assert int(replication.meta(con, "applied_seq")) == snap["seq"] == int(con.execute("SELECT seq FROM sqlite_sequence WHERE name='repl_log'").fetchone()[0])
        assert con.execute("SELECT COUNT(*) FROM repl_log").fetchone()[0] == 0      # 写しは正本の記録を持たない
        assert snap["sha256"] == replication.file_sha256(snap["path"])
        con.close()
    finally:
        snap["path"].unlink(missing_ok=True)


def test_apply_is_idempotent_and_replica_does_not_log_what_it_applies(monkeypatch, tmp_path):
    a, b = tmp_path / "A", tmp_path / "B"
    monkeypatch.setenv("NOESIS_DATA", str(a))
    with news_db.session() as db:
        store.upsert_items(db, _items(30))
        db.commit()
        db.query(NewsItem).filter(NewsItem.title == "記事3").delete()
        db.commit()
    replication.ensure_primary()
    floor = replication.status()["floor"]
    page = replication.changes(floor, 500, frozenset({"public"}))
    assert not page["has_more"]
    monkeypatch.setenv("NOESIS_DATA", str(b))
    news_db.engine()
    n1 = replica.apply_rows(page["rows"], page["until"])["applied"]
    n2 = replica.apply_rows(page["rows"], page["until"])["applied"]      # 同じページをもう一度（途中で止まった再開）: 二重にならない
    assert n1 == n2 and replica.applied_seq() == page["until"]
    with news_db.engine().connect() as c:
        assert c.exec_driver_sql("SELECT COUNT(*) FROM news_items").scalar() == 29
        assert c.exec_driver_sql("SELECT COUNT(*) FROM repl_log WHERE tbl = 'news_items'").scalar() == 0      # 取り込みの間は記録を止めている
        assert c.exec_driver_sql("SELECT COUNT(*) FROM repl_meta WHERE k = 'mute'").scalar() == 0
        assert c.exec_driver_sql("SELECT COUNT(*) FROM news_fts_word").scalar() == 29      # 写しの検索の索引は、写しの側の trigger が作る
    monkeypatch.setenv("NOESIS_DATA", str(b))
    with news_db.session() as db:      # 取り込みの後の写しの普通の書き込みは記録される（mute が残っていない）
        db.query(NewsItem).filter(NewsItem.title == "記事4").update({"title": "写しで変えた"})
        db.commit()
    assert any(t == "news_items" for t, _, _ in _log())


def test_upsert_or_ignore_and_replace_from_app_code_never_break_or_lose_the_log(isolated_data):
    """trigger の中の OR 句は、引き金の文の OR 句に上書きされる（SQLite の決まり）。app の upsert・OR IGNORE・OR REPLACE で、書き込みが落ちず記録も落ちないこと。"""
    with news_db.engine().begin() as c:
        c.exec_driver_sql("INSERT INTO news_meta (key, value) VALUES ('x', '1') ON CONFLICT(key) DO UPDATE SET value = excluded.value")
        c.exec_driver_sql("INSERT INTO news_meta (key, value) VALUES ('x', '2') ON CONFLICT(key) DO UPDATE SET value = excluded.value")
        c.exec_driver_sql("INSERT OR REPLACE INTO news_meta (key, value) VALUES ('x', '3')")
        c.exec_driver_sql("INSERT OR IGNORE INTO news_meta (key, value) VALUES ('y', '1')")
        c.exec_driver_sql("INSERT OR IGNORE INTO news_meta (key, value) VALUES ('y', '9')")
    rows = [r for r in _log() if r[0] == "news_meta" and r[1] in ('["x"]', '["y"]')]
    assert sorted(rows) == [("news_meta", '["x"]', "upsert"), ("news_meta", '["y"]', "upsert")]


def test_unique_conflict_inside_a_page_resolves_by_deferring_and_unresolvable_rolls_back(monkeypatch, tmp_path):
    monkeypatch.setenv("NOESIS_DATA", str(tmp_path / "B"))
    news_db.engine()

    def ent(i, key):
        return {"seq": i, "tbl": "entities", "pk": [i], "op": "upsert", "row": {"id": i, "key": key, "name": key, "type": "software", "first_seen": "2026-01-01 00:00:00", "last_seen": "2026-01-01 00:00:00", "article_count": 0, "sensitivity": "public", "ai_use": "allowed"}}
    replica.apply_rows([ent(1, "a"), ent(2, "b")], 10)
    # 圧縮で順序が入れ替わる例: id=2 が key を 'a' に取り、id=1 が先に key を 'c' へ移した（id=2 の行が先に届く）
    replica.apply_rows([ent(2, "a"), ent(1, "c")], 12)
    with news_db.engine().connect() as c:
        assert dict(c.exec_driver_sql("SELECT id, key FROM entities").fetchall()) == {1: "c", 2: "a"}
    before = replica.applied_seq()
    with pytest.raises(replica.ApplyConflict):      # どうしても解けない（同じページに同じ key を取る行が 2 つ）
        replica.apply_rows([ent(3, "dup"), ent(4, "dup")], 99)
    assert replica.applied_seq() == before      # applied_seq も行も進んでいない（ページごと戻る）
    with news_db.engine().connect() as c:
        assert c.exec_driver_sql("SELECT COUNT(*) FROM entities").scalar() == 2
    with pytest.raises(replica.ApplyConflict):      # 手元に無い表は黙って読み飛ばさない
        replica.apply_rows([{"seq": 100, "tbl": "no_such_table", "pk": [1], "op": "upsert", "row": {"id": 1}}], 100)


def _swap_state(monkeypatch, tmp_path, *, news: bool, incoming: bool, before: bool):
    monkeypatch.setenv("NOESIS_DATA", str(tmp_path / "S"))
    from noesis.config import data_dir

    d = data_dir()
    (d / "news").mkdir(exist_ok=True)
    rep = replica.rep_dir()
    (rep / "swap.json").write_text(json.dumps({"stage": "swapping", "seq": 77, "cluster_id": "c-1", "epoch": 3, "before": "before-X"}))
    if news:
        (d / "news" / "news.sqlite3").write_text("NEW" if not before and not incoming else "OLD")
        (d / "news" / "news.sqlite3-wal").write_text("stale-wal")
    if incoming:
        (rep / "incoming").mkdir(exist_ok=True)
        (rep / "incoming" / "news.sqlite3").write_text("NEW")
    if before:
        (rep / "before-X").mkdir()
        (rep / "before-X" / "news.sqlite3").write_text("OLD")
    return d / "news" / "news.sqlite3", rep


def test_recover_stopped_before_move_keeps_old_db(monkeypatch, tmp_path):
    news, rep = _swap_state(monkeypatch, tmp_path, news=True, incoming=True, before=False)
    replica.recover()
    assert news.read_text() == "OLD" and not (rep / "incoming" / "news.sqlite3").exists() and not (rep / "swap.json").exists()


def test_recover_stopped_between_the_two_renames_finishes_the_swap(monkeypatch, tmp_path):
    news, rep = _swap_state(monkeypatch, tmp_path, news=False, incoming=True, before=True)
    (news.parent / "news.sqlite3-wal").write_text("old-wal")      # 前の DB の WAL を新しい DB の隣に残さない
    replica.recover()
    assert news.read_text() == "NEW" and not (news.parent / "news.sqlite3-wal").exists() and (rep / "before-X" / "news.sqlite3").read_text() == "OLD"
    cfg = replication.load()
    assert (cfg["role"], cfg["cluster_id"], cfg["epoch"], cfg["applied_seq"]) == ("replica", "c-1", 3, 77)
    assert not (rep / "swap.json").exists()


def test_recover_stopped_after_swap_only_finishes_config(monkeypatch, tmp_path):
    news, rep = _swap_state(monkeypatch, tmp_path, news=True, incoming=False, before=True)
    replica.recover()
    assert replication.load()["applied_seq"] == 77 and not (rep / "swap.json").exists()


def test_recover_with_nothing_left_restores_the_old_db(monkeypatch, tmp_path):
    news, rep = _swap_state(monkeypatch, tmp_path, news=False, incoming=False, before=True)
    replica.recover()
    assert news.read_text() == "OLD"


def test_role_config_is_read_first_and_corrupt_file_is_set_aside(isolated_data):
    assert replication.load()["role"] == "none" and not replication.is_replica()
    replication.config_path().write_text("{not json")
    replication.config_path().touch()
    from noesis import filecache

    filecache.drop()
    assert replication.load()["role"] == "none"
    assert replication.config_path().with_suffix(".json.corrupt").exists()
    cfg = replication.ensure_primary()      # 初めて配るとき primary になり、cluster_id と世代ができる
    assert cfg["role"] == "primary" and len(cfg["cluster_id"]) == 36 and cfg["epoch"] == 1
    assert replication.ensure_primary()["cluster_id"] == cfg["cluster_id"]
    replication.save({"role": "replica"})
    with pytest.raises(replication.ReplicationError):      # 写しは配らない
        replication.ensure_primary()
    assert os.environ["NOESIS_DATA"]


# ---- 全部の取り直し（reset）: 受け取り・確かめ・差し替え。どこで止まっても前か次の状態 ----

class _FakeResp:
    def __init__(self, snap: dict, *, sha: str | None = None) -> None:
        self.snap = snap
        self.headers = {"x-repl-bytes": str(snap["bytes"]), "x-repl-seq": str(snap["seq"]), "x-repl-sha256": sha or snap["sha256"], "x-repl-counts": json.dumps(snap["counts"]),
                        "x-repl-cluster": snap["cluster_id"], "x-repl-epoch": str(snap["epoch"])}

    def iter_bytes(self, n: int = 1 << 20):
        with open(self.snap["path"], "rb") as f:
            while chunk := f.read(n):
                yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeClient:
    def __init__(self, snap: dict, *, sha: str | None = None) -> None:
        self.snap, self.sha = snap, sha

    def stream(self, path: str, **kw):
        return _FakeResp(self.snap, sha=self.sha)

    def get(self, path: str, **kw):
        return {"configs": []}


def _primary_snapshot(monkeypatch, tmp_path):
    monkeypatch.setenv("NOESIS_DATA", str(tmp_path / "P"))
    with news_db.session() as db:
        store.upsert_items(db, _items(40))
        db.add(Entity(key="e1", name="物", type="software"))
        db.commit()
    snap = replication.build_snapshot(frozenset({"public"}))
    news_db.forget_engines()
    writer.forget_all()
    return snap


def _local_replica(monkeypatch, tmp_path):
    monkeypatch.setenv("NOESIS_DATA", str(tmp_path / "R"))
    with news_db.session() as db:
        store.upsert_items(db, _items(3, start=1000))      # 写しに最初からある手元のデータ
        db.commit()
    replication.save({"role": "replica", "peer": {"url": "http://x", "name": "x", "enabled": True}})
    news_db.forget_engines()


def _titles(path) -> list[str]:
    con = sqlite3.connect(path)
    try:
        return sorted(r[0] for r in con.execute("SELECT title FROM news_items"))
    finally:
        con.close()


def test_reset_receives_verifies_swaps_and_keeps_one_previous_db(monkeypatch, tmp_path):
    snap = _primary_snapshot(monkeypatch, tmp_path)
    _local_replica(monkeypatch, tmp_path)
    out = replica.reset(_FakeClient(snap))
    assert out["seq"] == snap["seq"] and replica.applied_seq() == snap["seq"]
    cfg = replication.load()
    assert cfg["role"] == "replica" and cfg["cluster_id"] == snap["cluster_id"] and cfg["applied_seq"] == snap["seq"]
    assert len(_titles(news_db.path())) == 40
    befores = list(replica.rep_dir().glob("before-*"))
    assert len(befores) == 1 and _titles(befores[0] / "news.sqlite3") == ["記事1000", "記事1001", "記事1002"]
    assert not (replica.rep_dir() / "swap.json").exists() and not (replica.rep_dir() / "incoming").exists()
    replica.reset(_FakeClient(snap))      # もう一度（取り直しの繰り返し）でも前の DB は 1 世代
    assert len(list(replica.rep_dir().glob("before-*"))) == 1


def test_reset_refuses_to_start_when_disk_is_short_and_leaves_everything_as_it_was(monkeypatch, tmp_path):
    snap = _primary_snapshot(monkeypatch, tmp_path)
    _local_replica(monkeypatch, tmp_path)
    monkeypatch.setattr(replication, "free_bytes", lambda: 1024)
    with pytest.raises(replica.NeedsAttention) as exc:
        replica.reset(_FakeClient(snap))
    assert exc.value.status == 507 and "空き" in exc.value.message
    assert _titles(news_db.path()) == ["記事1000", "記事1001", "記事1002"] and not (replica.rep_dir() / "incoming").exists()
    assert not list(replica.rep_dir().glob("before-*"))


def test_reset_with_a_corrupt_download_never_touches_the_current_db(monkeypatch, tmp_path):
    snap = _primary_snapshot(monkeypatch, tmp_path)
    _local_replica(monkeypatch, tmp_path)
    with pytest.raises(replication.ReplicationError):
        replica.reset(_FakeClient(snap, sha="0" * 64))
    assert _titles(news_db.path()) == ["記事1000", "記事1001", "記事1002"] and not (replica.rep_dir() / "incoming").exists()
    bad = dict(snap, counts={**snap["counts"], "news_items": 41})      # 正本の申告した件数と合わない
    with pytest.raises(replication.ReplicationError):
        replica.reset(_FakeClient(bad))
    assert _titles(news_db.path()) == ["記事1000", "記事1001", "記事1002"]


@pytest.mark.parametrize("fail_at", [2, 3])
def test_a_failure_inside_the_swap_puts_the_old_db_back_at_once(monkeypatch, tmp_path, fail_at):
    """差し替えの os.replace の n 回目で失敗する（2 回目 = 前の DB の退避・以降 = WAL の退避・写真を置く）。動いたままで前の DB が戻り、再起動の recover は何もしない。
    電源断・kill（失敗の処理も動かない）の場合は、上の recover の 4 つの試験が、前か次のどちらかへ揃えることを確かめている。"""
    snap = _primary_snapshot(monkeypatch, tmp_path)
    _local_replica(monkeypatch, tmp_path)
    real, count = os.replace, [0]

    def flaky(src, dst):
        if not str(src).endswith(".tmp"):      # 設定・swap.json の原子的な書き込みは数えない。数えるのは 1 受け取りの確定・2 前の DB の退避・3 写真を置く
            count[0] += 1
            if count[0] == fail_at:
                raise OSError("電源断の模擬")
        return real(src, dst)
    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(OSError):
        replica.reset(_FakeClient(snap))
    monkeypatch.setattr(os, "replace", real)
    assert _titles(news_db.path()) == ["記事1000", "記事1001", "記事1002"]      # 失敗の直後に、動いたままで前の DB に戻っている
    assert not (replica.rep_dir() / "swap.json").exists() and not list(replica.rep_dir().glob("before-*"))
    assert replica.recover() == ""
    con = sqlite3.connect(news_db.path())
    assert con.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    con.close()
    out = replica.reset(_FakeClient(snap))      # 直ったら次の回で取り直せる
    assert out["seq"] == snap["seq"] and len(_titles(news_db.path())) == 40


def test_saving_the_role_never_waits_for_a_writer_that_waits_for_it(isolated_data):
    """目的: 役割の設定の書き込みが、書き手のスレッドと互いに待ち合って止まらない。
    根拠: 2026-12-25 に 2 台をつないだ直後の取り直しが 60 秒たっても始まらず、書き手が止まったまま（記事の保存も全部止まる）。見張りが設定の錠を持って書き手を待ち、
    書き手は写しの差し替えの中で同じ錠を待っていた。約 20 回に 1 回。"""
    import threading

    from noesis import writer

    busy, go = threading.Event(), threading.Event()

    def swap() -> None:      # 書き手の中で役割を書く仕事（replica._finish_swap と同じ）
        busy.set()
        go.wait(5)
        replication.save({"epoch": 3})
    jobs = [threading.Thread(target=lambda: writer.run("news.replication.swap", swap, user=False), daemon=True)]
    jobs[0].start()
    assert busy.wait(5)
    jobs += [threading.Thread(target=lambda: replication.save({"cluster_id": "c1"}), daemon=True),
             threading.Thread(target=lambda: replication.save_if(lambda c: c["role"] == "none", {"applied_seq": 7}), daemon=True)]      # 見張り（別のスレッド）が、書き手の仕事の間に書く
    for t in jobs[1:]:
        t.start()
    threading.Event().wait(0.3)
    go.set()
    for t in jobs:
        t.join(8)
    assert not [t for t in jobs if t.is_alive()]
    got = replication.load()
    assert (got["epoch"], got["cluster_id"], got["applied_seq"]) == (3, "c1", 7)      # どの書き込みも消えない
