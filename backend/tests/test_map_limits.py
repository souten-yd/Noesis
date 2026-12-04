"""目的: 知識の地図の点・線の上限が設定（map.limits）で決まり、API がその値と天井を返すこと。点が数万でも SQL が壊れない（SQLite の引数の上限に当たらない）こと。
  ①既定と天井・範囲外は拒む ②設定を変えると overview の点・線の数が変わり、応答の limits に使った値が入る（画面は固定の数を持たない）③合成の 40,000 点で overview・次数・配置・まとまりが
  1 回の SQL で通る ④応答の写し（rcache）は設定が変われば別のキー。
根拠: 利用者の指示（2026-11-29「地図の点数制限をもっと緩和・後からベンチマークして決定できるように」）・SQLite の SQLITE_MAX_VARIABLE_NUMBER（32,766）に `IN (?, ?, …)` が当たる懸念。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from noesis import db as news_db
from noesis import kg_view, settings, things
from noesis.sources import ConfigError


def test_limits_default_ceiling_and_validation(client):
    """既定は設定に入っていて、天井を超える・床を割る値は ConfigError。API の設定の応答にも出る。"""
    lim = settings.load()["map"]["limits"]
    assert lim == settings.MAP_LIMIT_DEFAULT and set(lim) == set(settings.MAP_LIMIT_CEIL)
    assert settings.MAP_LIMIT_CEIL["nodes"] >= 100_000 and settings.MAP_LIMIT_CEIL["edges"] >= 300_000
    for k, v in (("nodes", settings.MAP_LIMIT_CEIL["nodes"] + 1), ("edges", 0), ("isolated", -1)):
        with pytest.raises(ConfigError):
            settings.normalize({"map": {"limits": {k: v}}})
    assert settings.normalize({"map": {"limits": {"nodes": 777}}})["map"]["limits"]["nodes"] == 777
    assert client.get("/api/v1/news/settings").json()["settings"]["map"]["limits"] == lim


def _seed(n_nodes: int, n_edges: int, n_iso: int = 0) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    eng = news_db.engine()
    n = n_nodes + n_iso
    with eng.begin() as c:
        c.exec_driver_sql("INSERT INTO entities (id, key, name, type, first_seen, last_seen, article_count, sensitivity, ai_use) VALUES (?,?,?,?,?,?,1,'public','allowed')",
                          [(i + 1, f"e{i}", f"E{i}", "org", now, now) for i in range(n)])
        rows = []
        for i in range(n_edges):
            a = i % n_nodes
            b = (a + 1 + (i // n_nodes) * 7 + i % 13) % n_nodes
            if a == b:
                b = (b + 1) % n_nodes
            rows.append((a + 1, b + 1, f"t{i // n_nodes}", 1, 0.5, 1, now, "", "", "", "public", "allowed"))
        c.exec_driver_sql("INSERT OR IGNORE INTO relationships (subject_id, object_id, type, directed, confidence, status, evidence_count, last_at, activity_model, activity_version, activity_by, sensitivity, ai_use) "
                          "VALUES (?,?,?,?,?,'extracted',?,?,?,?,?,?,?)", rows)
        c.exec_driver_sql("INSERT INTO communities (id, name, size, rep_id, top_ids, computed_at) VALUES (1, 'big', ?, 1, '[1,2]', ?)", (n_nodes, now))
        c.exec_driver_sql("INSERT INTO entity_communities (entity_id, community_id) VALUES (?, 1)", [(i + 1,) for i in range(n_nodes)])
        c.exec_driver_sql("INSERT INTO news_meta (key, value) VALUES ('map_layout_ver', '1')")
        c.exec_driver_sql("INSERT INTO map_layout (entity_id, x, y, importance) VALUES (?,?,?,0.5)", [(i + 1, float(i), float(-i)) for i in range(n_nodes)])


def test_overview_40000_nodes_single_sql_and_settings_drive_limits(client):
    """点 40,000（SQLite の引数の上限 32,766 を超える）で overview・次数・配置・まとまりの中が通る。設定の上限が点・線の数になり、応答の limits に出る。"""
    _seed(40_000, 60_000, 50)
    cfg = settings.load()
    cfg["map"]["limits"].update({"nodes": 40_000, "edges": 50_000, "isolated": 20, "community_nodes": 35_000, "community_edges": 40_000})
    settings.save(cfg)
    o = client.get("/api/v1/things/map/overview").json()
    assert len(o["nodes"]) == 40_000 and len(o["edges"]) == 50_000 and o["truncated"] is True and len(o["isolated"]) == 20
    assert o["limits"] == {"nodes": 40_000, "edges": 50_000, "isolated": 20, "ceiling": settings.MAP_LIMIT_CEIL} and o["limit"] == 40_000
    assert sum(1 for n in o["nodes"] if "x" in n) == 40_000 and o["layout"]["placed"] == 40_000 and all(n["community"] == 1 for n in o["nodes"][:100])
    cfg["map"]["limits"].update({"nodes": 3_000, "edges": 4_000})      # 設定を変えると別の応答（写しのキーに入る）
    settings.save(cfg)
    o2 = client.get("/api/v1/things/map/overview").json()
    assert len(o2["nodes"]) == 3_000 and len(o2["edges"]) <= 4_000 and o2["limits"]["nodes"] == 3_000
    assert client.get("/api/v1/things/map/overview?limit=500&edges=100").json()["limits"] == {**o2["limits"], "nodes": 500, "edges": 100}      # 引数は設定より優先（天井まで）
    assert client.get(f"/api/v1/things/map/overview?limit={settings.MAP_LIMIT_CEIL['nodes'] + 1}").status_code == 422
    cm = client.get("/api/v1/things/map/community/1").json()
    assert len(cm["nodes"]) == 35_000 and len(cm["edges"]) <= 40_000 and cm["limits"]["nodes"] == 35_000
    with news_db.session() as db:
        deg = kg_view.degrees(db, list(range(1, 40_001)), ["public"])
        assert len(deg) == 40_000 and sum(d for d, _ in deg.values()) == 2 * _count_edges(db)


def _count_edges(db) -> int:
    return int(db.connection().exec_driver_sql("SELECT count(*) FROM relationships").scalar())


def test_id_list_is_one_argument():
    """点の番号は JSON の配列 1 つで渡す（引数の数は点の数によらない）。"""
    assert json.loads(kg_view.id_list(range(100_000))) == list(range(100_000)) and things.OVERVIEW_LIMIT_MAX >= 100_000


def test_overview_is_precompressed_etagged_and_rounded(client):
    """目的: 全体の地図の応答が、作り置きの gzip・ETag（If-None-Match で 304）・丸めた座標で返ること（地図を開く時間の短縮。点を減らさず、見た目を変えない）。
      ①gzip を受け付ける要求は Content-Encoding: gzip で、展開すると素の応答と同じ ②同じ中身なら ETag が同じで、If-None-Match で 304（本文なし）③gzip を断る要求は素の JSON
      ④座標は小数 4 桁・重要度は 4 桁で、点・線の数は変わらない ⑤2 回目はキャッシュの写し（hit）でも ETag は同じ ⑥DB が変わって中身が変われば ETag が変わり、古い ETag では 200。
    根拠: 利用者の依頼（2026-12-02「地図の表示が遅い。点数を保ったままデータの圧縮や転送高速化」）。サーバーの毎回の圧縮は QNAP の CPU に重いので、計算したときに 1 回だけ作ってキャッシュに持つ。"""
    import gzip

    _seed(300, 700, 5)
    with news_db.engine().begin() as c:
        c.exec_driver_sql("UPDATE map_layout SET x = 12.3456789, y = -98.7654321, importance = 0.123456789 WHERE entity_id = 1")
    url = "/api/v1/things/map/overview"
    r = client.get(url, headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip" and r.headers["x-cache"] == "miss"
    etag = r.headers["etag"]
    assert etag.startswith('W/"') and "no-cache" in r.headers["cache-control"] and r.headers["vary"] == "Accept-Encoding"
    first = r.json()      # クライアントが展開済み
    n1 = next(n for n in first["nodes"] if n["id"] == 1)
    assert (n1["x"], n1["y"], n1["importance"]) == (12.3457, -98.7654, 0.1235)
    assert len(first["nodes"]) == 300 and len(first["edges"]) > 0 and len(first["isolated"]) == 5
    plain = client.get(url, headers={"Accept-Encoding": "identity"})      # ③ gzip を断る
    assert "content-encoding" not in plain.headers and plain.json() == first and plain.headers["etag"] == etag and plain.headers["x-cache"] == "hit"
    gz = client.get(url, headers={"Accept-Encoding": "gzip"})
    assert gz.json() == first and int(gz.headers["content-length"]) < int(plain.headers["content-length"]) / 3      # 送る量（Content-Length）は素の 1/3 未満
    nm = client.get(url, headers={"If-None-Match": etag, "Accept-Encoding": "gzip"})
    assert nm.status_code == 304 and nm.content == b"" and nm.headers["etag"] == etag
    assert client.get(url, headers={"If-None-Match": '"zzz", ' + etag}).status_code == 304      # 複数の印の中にあっても
    assert client.get(url, headers={"If-None-Match": 'W/"other"'}).status_code == 200
    with news_db.engine().begin() as c:      # 中身が変わる（1 点の座標）
        c.exec_driver_sql("UPDATE map_layout SET x = 50 WHERE entity_id = 1")
    changed = client.get(url, headers={"If-None-Match": etag})
    assert changed.status_code == 200 and changed.headers["etag"] != etag and next(n for n in changed.json()["nodes"] if n["id"] == 1)["x"] == 50.0
    # 作り置きの gzip は、bytes のまま同じ（都度圧縮していない）
    from noesis import rcache
    assert gzip.decompress(next(v[2] for v in rcache._store.values() if v[2])) == next(v[1] for v in rcache._store.values() if v[2])  # noqa: SLF001


def test_overview_first_is_prefix_of_full_with_frame_and_degrees(client):
    """目的: 「最初の 1 枚」（?first=N）が、全体と同じ順位の先頭 N 点とその間の線だけを返し、あとから届く全体と絵が食い違わないための材料（全体の点の数・全体の degree の分布・
    全体の見える範囲）を付けること。全体が N 以下なら、ふつうの全体を返す（first は付かない）。機密の区分は全体と同じに効く。
    根拠: 利用者 2026-12-04「知識の地図も、抜本的に初期表示を軽量化できないか」。1 万点・3 万本を一度に描くと携帯で 3 秒かかった（docs/design-map-performance.md）。"""
    import math

    _seed(400, 1200, n_iso=20)
    full = client.get("/api/v1/things/map/overview").json()
    head = client.get("/api/v1/things/map/overview?first=100").json()
    assert "first" not in full and len(full["nodes"]) == 400 and len(full["isolated"]) == 20
    assert [n["id"] for n in head["nodes"]] == [n["id"] for n in full["nodes"]][:100]      # 同じ順位の先頭
    keep = {n["id"] for n in head["nodes"]}
    assert head["edges"] and all(e["source"] in keep and e["target"] in keep for e in head["edges"]) and len(head["edges"]) <= 100 * things.FIRST_EDGE_RATIO
    assert head["isolated"] == []      # 孤立した点は全体と一緒に届く
    f = head["first"]
    assert f["of"] == 400 and f["degrees"] == sorted((n["degree"] for n in full["nodes"]), reverse=True)
    # 見える範囲は全体の配置（_seed は (i, -i)）で決まる: 中心から 97% の点が入る範囲に余白 20
    rs = sorted(math.hypot(i, -i) for i in range(400))
    lim = rs[int(400 * things.FRAME_KEEP)]
    inner = [i for i in range(400) if math.hypot(i, -i) <= lim]
    assert f["frame"] == {"x": [min(inner) - 20.0, max(inner) + 20.0], "y": [-max(inner) - 20.0, -min(inner) + 20.0]}
    assert head["totals"]["with_relations"] == full["totals"]["with_relations"] and head["limits"]["nodes"] == full["limits"]["nodes"]
    # 全体が first 以下なら、ふつうの全体（画面は 2 回目を取りに行かない）
    same = client.get("/api/v1/things/map/overview?first=400").json()
    assert "first" not in same and len(same["nodes"]) == 400 and len(same["isolated"]) == 20
    assert client.get("/api/v1/things/map/overview?first=5").status_code == 422
