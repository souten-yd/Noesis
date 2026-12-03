"""役割の切り替え（段 R3）の単体の試験: 記録の揃え直し・昇格の条件・書き込みの止め・突き合わせの足し方（冪等・鍵で付け替え）・渡せない行の検査。

目的: ①昇格・降格のとき repl_log が「最後の seq の続き」になり、写しの手元だけの書き込みは記録し直される ②取り直しの済んでいない写しは昇格しない（空・古い DB を正本にしない）
③fence 中は API の書き込みだけが 503 になり、読み・/replication/*・正本の中の呼び出しは通る ④突き合わせの足し方は冪等で、分かれたあとに作った行の id でなく自然な鍵（URL・key）で付け替わる
⑤写しへ渡せない行があれば切り替えを断る。根拠: docs/REPLICATION.md 6 章・15 章、2026-12-01 利用者の方針（データの安全が最優先）。2 台の本物の通信は test_replication_switch_duo.py。通信しない。
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone

import pytest

from noesis import auth, db as news_db, replication, replication_merge, replication_switch as sw, sources, store
from noesis.db import Entity, NewsItem


def _items(n: int, start: int = 0) -> list[dict]:
    now = datetime.now(timezone.utc)
    return [sources.make_item(kind="news", source="s", source_key="s", title=f"記事{start + i}", url=f"https://n.example.test/{start + i}", summary="要約", image=None, published=now) for i in range(n)]


def _log() -> list[tuple]:
    con = replication.ro()
    try:
        return [tuple(r) for r in con.execute("SELECT seq, tbl, op FROM repl_log WHERE tbl <> '_origin' ORDER BY seq")]
    finally:
        con.close()


def test_rebase_relogs_local_writes_after_the_applied_seq(isolated_data):
    with news_db.session() as db:
        store.upsert_items(db, _items(2))
        db.commit()
    n = len(_log())
    assert n >= 2
    assert replication.rebase_log(500, keep_local=True) == n
    log = _log()
    assert [s for s, _, _ in log] == list(range(501, 501 + n))      # 続きの番号で記録し直した
    con = replication.ro()
    assert replication.latest_seq(con) == 500 + n and replication.meta(con, "floor") == "500"
    con.close()
    assert replication.rebase_log(900, keep_local=False) == 0 and _log() == []
    con = replication.ro()
    assert replication.latest_seq(con) == 900
    con.close()
    with news_db.session() as db:      # 次の書き込みは 901 から
        store.upsert_items(db, _items(1, 10))
        db.commit()
    assert min(s for s, _, _ in _log()) == 901


def test_promote_refuses_a_replica_that_never_received_a_copy(isolated_data):
    replication.save({"role": "replica", "cluster_id": "", "epoch": 1})
    with pytest.raises(replication.ReplicationError):
        sw.promote("auto")
    assert replication.load()["role"] == "replica"      # 何も変えない


def test_promote_bumps_epoch_above_the_peer_and_records_the_common_seq(isolated_data):
    news_db.engine()
    replication.save({"role": "replica", "cluster_id": "c-1", "epoch": 2})
    replication.set_marks(77, "c-1", 2)
    out = sw.promote("auto", peer_epoch=5)
    cfg = replication.load()
    assert out["epoch"] == 6 == cfg["epoch"] and cfg["role"] == "primary" and cfg["last_seen_primary_seq"] == 77 and cfg["promoted_at"]
    con = replication.ro()
    assert replication.latest_seq(con) >= 77 and replication.meta(con, "floor") == "77"      # 手元だけの書き込み（この試験では起動時の初期の行）は 78 から記録し直される
    assert all(seq > 77 for (seq,) in con.execute("SELECT seq FROM repl_log"))
    con.close()


def test_forbidden_total_counts_rows_a_replica_with_a_narrow_key_cannot_hold(isolated_data):
    with news_db.session() as db:
        db.add_all([Entity(key="pub", name="p", type="software"), Entity(key="sec", name="s", type="software", sensitivity="confidential")])
        db.commit()
    assert replication.forbidden_total(frozenset({"public"})) == 1
    assert replication.forbidden_total(frozenset({"public", "confidential"})) == 0
    with pytest.raises(replication.ReplicationError):      # 切り替えは、渡せない行があれば始めない
        replication.save({"role": "primary", "cluster_id": "c", "epoch": 1})
        sw.sw_begin(frozenset({"public"}), "127.0.0.1", {"cluster_id": "c", "epoch": 1})
    assert replication.fenced() is False


def test_fence_blocks_only_writes_and_expires(isolated_data):
    seen: list[str] = []

    async def app(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def call(method: str, path: str, headers=()) -> int:
        out: list[dict] = []

        async def send(m):
            out.append(m)
        await sw.WriteFence(app)({"type": "http", "method": method, "path": path, "headers": list(headers)}, None, send)
        return out[0]["status"]

    replication.save({"role": "primary", "cluster_id": "c", "epoch": 1, "fence": {"kind": "switch", "id": "x", "until": time.time() + 60}})
    assert asyncio.run(call("PUT", "/api/v1/news/prefs")) == 503
    assert asyncio.run(call("GET", "/api/v1/news/prefs")) == 200
    assert asyncio.run(call("POST", "/api/v1/replication/ops")) == 200
    assert asyncio.run(call("POST", "/api/v1/auth/login")) == 200
    assert asyncio.run(call("PUT", "/api/v1/news/prefs", [(auth.INTERNAL_HEADER.encode(), auth.internal_secret().encode())])) == 200      # 正本の中の呼び出し
    assert asyncio.run(call("PUT", "/api/v1/news/prefs", [(auth.INTERNAL_HEADER.encode(), b"forged")])) == 503
    replication.save({"fence": {"kind": "switch", "id": "x", "until": time.time() - 1}})
    assert replication.fenced() is False and asyncio.run(call("PUT", "/api/v1/news/prefs")) == 200      # 期限で自然に切れる
    replication.save({"fence": {"kind": "yield", "common_seq": 0, "winner_epoch": 3, "since": 0}})
    assert replication.fenced() is True      # 突き合わせで負けた側は期限で解けない


def _bundle() -> dict:
    return {"items": {
        "entities": [{"key": "e-new", "row": {"key": "e-new", "name": "新", "type": "software", "first_seen": "2026-12-01 00:00:00", "last_seen": "2026-12-01 00:00:00", "article_count": 1, "sensitivity": "public", "ai_use": "allowed"}, "aliases": ["別名"]}],
        "articles": [{"url": "https://x.example.test/a", "row": {"kind": "news", "source": "s", "source_key": "s", "title": "負けた側の記事", "url": "https://x.example.test/a", "summary": "", "published_at": "2026-12-01 00:00:00",
                                                           "fetched_at": "2026-12-01 00:00:00", "topics": "[]", "gist": "", "summary_ja": "", "canon_url": "", "guid": ""}, "body": None, "cold": None, "translation": None, "entities": ["e-new"]}],
        "relationships": [{"subject": "e-new", "object": "e-gone", "row": {"type": "uses", "confidence": 0.5, "status": "extracted", "evidence_count": 0, "activity_model": "", "activity_version": "", "activity_by": ""}}],
        "actions": [{"user_id": 1, "url": "https://x.example.test/a", "action": "star", "at": "2026-12-01 00:00:00"}],
        "claims": [], "events": [], "watch": [], "notes": []}, "configs": []}


def test_merge_apply_is_idempotent_and_rebinds_by_natural_keys(isolated_data):
    with news_db.session() as db:      # 自分（勝った側）には、同じ id 1 で別の記事がある（分かれたあとに両方が採番した）
        store.upsert_items(db, _items(1))
        db.commit()
    first = replication_merge.apply(_bundle())
    assert first["added"]["news_items"] == 1 and first["added"]["entities"] == 1 and first["added"]["entity_aliases"] == 1 and first["added"]["article_entities"] == 1
    assert first["added"]["news_actions"] == 1
    assert first["unresolved"] == {"relationships": 1}      # 相手の物が自分に無い関係は足さず、数える
    again = replication_merge.apply(_bundle())
    assert again["added"] == {} and again["duplicate"]["news_items"] == 1 and again["duplicate"]["news_actions"] == 1      # 2 回当てても増えない
    with news_db.session() as db:
        assert db.query(NewsItem).count() == 2 and db.query(Entity).count() == 1
        mine = db.query(NewsItem).filter(NewsItem.url == "https://x.example.test/a").one()
        assert mine.id != 0 and db.query(NewsItem).filter(NewsItem.url.like("https://n.example.test/%")).count() == 1      # 自分の記事は守られる
    log = [t for _, t, _ in _log()]
    assert "news_items" in log      # 勝った側の記録に載る（負けた側が取り直すときの写真に入る）


def test_merge_config_conflict_keeps_the_winner_and_reports(isolated_data, tmp_path):
    """両方が変えた設定は項目ごとに合わせる（勝った側の値を優先・相手にだけある項目は足す）。同じ項目の食い違いだけ知らせる（2026-12-02 利用者: 取得先などの差分同期）。"""
    news = replication.data_dir() / "news"
    news.mkdir(parents=True, exist_ok=True)
    (news / "prefs.json").write_text('{"1": {"a": 1}}', encoding="utf-8")
    replication.refresh_configs(force=True)
    st = {"config_conflicts": [], "config_adopted": []}
    replication_merge._merge_config({"name": "prefs", "body": '{"1": {"a": 2, "b": 1}}'}, "2000-01-01T00:00:00Z", st)      # 自分も分かれたあとに変えた
    assert st["config_conflicts"] == ["prefs:1/a"] and st["config_merged"] == ["prefs"]
    assert json.loads((news / "prefs.json").read_text()) == {"1": {"a": 1, "b": 1}}
    st = {"config_conflicts": [], "config_adopted": []}
    replication_merge._merge_config({"name": "prefs", "body": '{"theirs": 1}'}, "2999-01-01T00:00:00Z", st)      # 自分は分かれたあとに変えていない
    assert st["config_adopted"] == ["prefs"] and json.loads((news / "prefs.json").read_text()) == {"theirs": 1}


def test_status_is_readable_with_a_controldeck_link_key_but_changes_are_not(client):
    """ControlDeck（scope=link）が役割・世代・cluster_id・latest を読める。changes・snapshot・configs は peer だけ。status は役割を変えない。"""
    from fastapi.testclient import TestClient

    def keyed(scope: str) -> TestClient:
        c = TestClient(client.app)
        c.headers.update({"Authorization": f"Bearer {auth.create_token(1, 't' + scope, scope=scope)['token']}"})
        return c
    link, peer, read = keyed("link"), keyed("peer"), keyed("read")
    r = link.get("/api/v1/replication/status")
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "none" and {"epoch", "cluster_id", "latest", "platform", "version"} <= set(body)
    assert replication.load()["role"] == "none"      # 読んだだけで正本にならない
    assert peer.get("/api/v1/replication/status").status_code == 200
    assert read.get("/api/v1/replication/status").status_code == 403
    assert client.get("/api/v1/replication/status").status_code in (401, 403)      # 鍵なしの session も通さない
    for path in ("changes", "snapshot", "configs"):
        assert link.get(f"/api/v1/replication/{path}").status_code == 403
    assert link.post("/api/v1/replication/ops", json={"cluster_id": "x", "ops": []}).status_code == 403


def test_stale_tick_cannot_fence_a_machine_that_already_became_a_replica(isolated_data):
    """2026-12-02 に duo を繰り返して見つけた競合: 見張りが古い読み（まだ正本）のまま、finish で写しになった機械へ yield の止めを書き戻していた。
    書くのは同じ錠の中で条件を確かめる（save_if）。写しの機械に残った止めは効かない（fence_state）。"""
    replication.save({"role": "replica", "cluster_id": "c", "epoch": 2})
    assert replication.save_if(lambda c: c["role"] == "primary", {"fence": {"kind": "yield", "winner_epoch": 2}}) is None
    assert replication.load()["fence"] is None
    replication.save({"fence": {"kind": "yield", "winner_epoch": 2, "common_seq": 0, "since": 0}})      # 何かの拍子に残っても
    assert replication.fenced() is False and replication.is_passive() is True      # 写しは写しとして止まっているだけ


def test_preferred_auto_picks_the_qpkg_machine_as_qnap(isolated_data, monkeypatch):
    """好みの正本が空（自動）のときは platform=qnap の機械。QNAP の起動台本は env -i で QNAP_QPKG を落とす（#139）ので、NOESIS_INSTALL=qpkg でも qnap と見る。"""
    cfg = replication.load()
    assert cfg["preferred"] == ""
    monkeypatch.delenv("QNAP_QPKG", raising=False)
    monkeypatch.delenv("NOESIS_INSTALL", raising=False)
    assert sw.i_am_preferred(cfg, {"platform": "linux"}) is False      # 普通の Linux は好みではない
    monkeypatch.setenv("NOESIS_INSTALL", "qpkg")
    assert sw.i_am_preferred(cfg, {"platform": "linux"}) is True      # QPKG の機械は QNAP として好みの正本
    assert sw.i_am_preferred(cfg, {"platform": "qnap"}) is False      # 相手も QNAP なら決めない（指定が要る）
    monkeypatch.delenv("NOESIS_INSTALL")
    assert sw.i_am_preferred(cfg, {"platform": "qnap"}) is False      # Linux 側は、相手が QNAP でも自分を好みとは見ない


def test_back_token_carries_the_link_sensitivities_and_follows_setting_changes(isolated_data):
    """目的: 戻りの鍵（peer_back_token）の区分に、正本として配る側の link.allow_confidential を足す。足さないと元の正本（QNAP）へ戻る
    取り直しで機密の行が落ち、QNAP が正本に戻れなかった（R5 の予行演習・2026-12-02）。設定を変えたら鍵も作り直す。"""
    from noesis import peer, settings

    auth.create_user("admin", "pw-long-enough-123")
    cfg = settings.load()
    cfg["link"]["allow_confidential"] = True
    settings.save(cfg)
    first = peer.mint_back_token("qnap")
    assert set(auth.token_user(first).sens.split(",")) >= {"public", "confidential"}
    assert peer.mint_back_token("qnap") == first                          # 変わらなければ使い回す
    cfg["link"]["allow_confidential"] = False
    settings.save(cfg)
    second = peer.mint_back_token("qnap")
    assert second != first and auth.token_user(first) is None             # 古い区分の鍵は取り消す
    assert auth.token_user(second).sens == "public"


def _as_long_running_empty_machine(monkeypatch, hours: float = 5.0) -> None:
    """何時間も動いていた空の機械（起動時刻 _boot が古い）が、いま写しになった状態にする。

    time.monotonic() は OS の起動からの秒なので、再起動の直後（起動から hours 未満）は「hours 前」が負になり、
    max(0, …) で潰れて試験が崩れる（2026-12-03 の再起動の後に発生）。切り替えの部品の時計を 1 日進めて独立させる。"""
    shift = 24 * 3600.0
    real = time.monotonic
    monkeypatch.setattr(sw.time, "monotonic", lambda: real() + shift)
    monkeypatch.setitem(sw._rt, "primary_ok", sw.time.monotonic() - hours * 3600)
    monkeypatch.setitem(sw._rt, "was_replica", False)
    monkeypatch.delenv("NOESIS_REPL_PROMOTE_SECONDS", raising=False)


def test_pairing_restarts_the_unreachable_clock_and_zero_promote_seconds_means_ten_minutes(isolated_data, monkeypatch):
    """R5 の実機（2026-12-02）: つないで 2 分で「届かないため正本になりました」。起こりが起動時刻のままだった。"""
    news_db.engine()
    _as_long_running_empty_machine(monkeypatch)
    replication.save({"role": "replica", "cluster_id": "", "epoch": 0, "promote_seconds": 0})
    assert sw.promote_after() == 600.0      # 0（設定なし）は既定の 10 分
    assert sw.unreachable_seconds() > 4 * 3600      # つないだ直後でも、起こりが古いままなら届かない時間が何時間にもなる（不具合の再現）
    sw.note_reachable()      # つないだ（peer._become_replica）
    assert sw.unreachable_seconds() < 5


def test_tick_does_not_promote_a_fresh_replica_while_the_first_copy_is_in_progress(isolated_data, monkeypatch):
    news_db.engine()
    _as_long_running_empty_machine(monkeypatch)
    replication.save({"role": "replica", "cluster_id": "c-1", "epoch": 1, "promote_seconds": 0})
    replication.set_marks(5, "c-1", 1)
    monkeypatch.setattr(sw, "_probe", lambda timeout=5.0: None)      # 正本は大きな写真を作っていて、info に答えない
    sw._replica_tick(replication.load())      # 写しになって最初の周期
    assert replication.load()["role"] == "replica"
    monkeypatch.setitem(sw._rt, "primary_ok", time.monotonic() - 3600)
    with sw.replica._lock:
        sw._replica_tick(replication.load())
    assert replication.load()["role"] == "replica" and sw.unreachable_seconds() < 5


def test_auto_promote_waiting_for_the_copy_rechecks_that_the_primary_is_still_unreachable(isolated_data, monkeypatch):
    news_db.engine()
    replication.save({"role": "replica", "cluster_id": "c-1", "epoch": 1})
    replication.set_marks(5, "c-1", 1)
    monkeypatch.delenv("NOESIS_REPL_PROMOTE_SECONDS", raising=False)
    sw.note_reachable()      # 昇格の鍵を待つ間に、正本へ届いた
    with pytest.raises(replication.ReplicationError):
        sw.promote("auto", recheck=True)
    assert replication.load()["role"] == "replica"


def test_replaced_db_files_are_reopened_not_kept_through_the_old_connection(isolated_data):
    """R5 の実機（2026-12-02 08:03）: 取り直しで auth.sqlite3 が新しいファイルに差し替わったあと、動いているプロセスが古いファイルへの接続を使い続け disk I/O error が出続けた。
    名前があるかだけでなく、ファイルの同一性（inode）で見て、差し替わったら開き直す。"""
    import os
    import shutil
    import sqlite3

    from noesis import auth
    from noesis.config import data_dir

    auth.create_user("admin", "pw-pw-pw-pw-pw")
    token = auth.login("admin", "pw-pw-pw-pw-pw", "127.0.0.1")
    token = token[0] if isinstance(token, tuple) else token
    assert auth.session_user(token) is not None
    live = data_dir() / "auth.sqlite3"
    copy = data_dir() / "auth.copy"
    src, dst = sqlite3.connect(live), sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.close()
    auth.logout(token)
    assert auth.session_user(token) is None      # 古いファイルでは、この session はもう無い
    for suf in ("-wal", "-shm"):
        (data_dir() / f"auth.sqlite3{suf}").unlink(missing_ok=True)
    os.replace(copy, live)      # 写しの取り直しと同じ: 別のファイルが同じ名前に来る
    assert auth.session_user(token) is not None      # 差し替えのあとも、新しいファイルを開き直して通る（古い接続のままなら None か I/O エラー）
    # ニュース DB も同じ
    eng1 = news_db.engine()
    ndb = news_db.path()
    shutil.copy(ndb, str(ndb) + ".copy")
    for suf in ("-wal", "-shm"):
        os.path.exists(str(ndb) + suf) and os.unlink(str(ndb) + suf)
    os.replace(str(ndb) + ".copy", ndb)
    assert news_db.engine() is not eng1


def test_replica_status_reports_applied_seq_in_the_primary_numbering(isolated_data):
    """写しの latest は手元の記録の番号で、正本の番号とは別の数え方。ControlDeck が latest どうしを引き算して
    実際には無い 206 万件の遅れを出していた（2026-12-02）。写しは正本の番号での取り込み済みの位置 applied_seq を返す。"""
    replication.save({"role": "replica", "cluster_id": "c", "epoch": 2})
    import sqlite3

    from noesis import db as news_db

    replication.status_readonly()                         # 表（repl_meta）を用意させる
    con = sqlite3.connect(news_db.path())
    try:
        con.execute("INSERT INTO repl_meta (k, v) VALUES ('applied_seq', '3547869') ON CONFLICT(k) DO UPDATE SET v = excluded.v")
        con.commit()
    finally:
        con.close()
    body = replication.status_readonly()
    assert body["role"] == "replica" and body["applied_seq"] == 3547869
    replication.save({"role": "primary", "cluster_id": "c", "epoch": 3})
    assert "applied_seq" not in replication.status_readonly()      # 正本は自分の latest が位置そのもの


def test_primary_asked_to_switch_before_it_has_the_peers_road_answers_409_not_500(isolated_data):
    """目的: 正本が、相手の道（hello で届く URL と鍵）をまだ受け取る前に「いま切り替える」を受けても、500 にせず 409 で待てば通ると返す。
    根拠: 負荷の高い機械で duo の試験が 500 で落ちた（2026-12-02。peer.PeerError が ReplicationError に包まれず素通りしていた）。"""
    replication.save({"role": "primary", "cluster_id": "c1"})
    with pytest.raises(replication.ReplicationError) as ei:
        sw.request_switch()
    assert ei.value.status == 409
