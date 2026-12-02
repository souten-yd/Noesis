"""DB の外にある物（画像・取得の状態・上限の集計・外した語）の同期の単体の試験（docs/REPLICATION.md 4.8）。

目的: ①画像は名前（中身の sha256）の差分だけ運ぶ（既にあるものは取らない・壊れた中身は置かない・正本に無い物は消す・空の一覧では消さない）
②取得の状態は変わった取得先だけ運び、正本に無い取得先は消える ③上限の集計は写しが減らさない（大きい方） ④正本は写しには配らない。
根拠: 2026-12-02 利用者「同期は、データベースへ投入する全てのデータを想定しているが合っているか？」。2 台の本物の通信は test_replication_files_duo.py。
通信しない（正本の関数を、置き場を切り替えて直接呼ぶ偽の client）。
"""
from __future__ import annotations

import base64
import hashlib
import os
import struct
import zlib
from contextlib import contextmanager
from pathlib import Path

import pytest

from noesis import connectors, llm, polling, replication, replication_files, writer


def png(w: int = 64, h: int = 64, seed: int = 0) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\x00" + bytes((seed + x) % 256 for x in range(w * 3)) for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


@pytest.fixture()
def two(tmp_path, monkeypatch):
    primary, replica = tmp_path / "primary", tmp_path / "replica"
    primary.mkdir()
    replica.mkdir()

    @contextmanager
    def at(path):
        old = os.environ["NOESIS_DATA"]
        os.environ["NOESIS_DATA"] = str(path)
        try:
            yield
        finally:
            os.environ["NOESIS_DATA"] = old

    class Fake:
        """正本の関数を、正本の置き場に切り替えて呼ぶ（HTTP の代わり）。"""

        def get(self, path, **kw):
            with at(primary):
                assert path.endswith("/files/images")
                return {"images": replication_files.image_listing()}

        def post(self, path, payload):
            with at(primary):
                if path.endswith("/files/images"):
                    return {"files": replication_files.image_batch(payload["names"])}
                return replication_files.state_diff(payload["have"], payload.get("usage_sha", ""))

    monkeypatch.setattr(replication_files, "EVERY_SECONDS", 0.0)
    os.environ["NOESIS_DATA"] = str(replica)
    return primary, replica, Fake(), at


def put(root: Path, data: bytes) -> str:
    name = f"{hashlib.sha256(data).hexdigest()}.png"
    d = root / "artifacts" / "images"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(data)
    return name


def test_images_only_missing_ones_are_fetched_and_gone_ones_are_deleted(two):
    primary, replica, cl, at = two
    a, b, c = put(primary, png(seed=1)), put(primary, png(seed=2)), put(primary, png(seed=3))
    old = put(replica, png(seed=9))      # 正本に無い物
    keep = put(replica, png(seed=1))      # 同じ物（取らない）
    mtime = (replica / "artifacts" / "images" / keep).stat().st_mtime_ns
    res = replication_files.sync_images(cl)
    assert res == {"fetched": 2, "deleted": 1, "total": 3}
    names = {p.name for p in (replica / "artifacts" / "images").iterdir()}
    assert names == {a, b, c} and old not in names
    assert (replica / "artifacts" / "images" / keep).stat().st_mtime_ns == mtime      # 既にある物は書き直さない
    assert replication_files.sync_images(cl) == {"fetched": 0, "deleted": 0, "total": 3}      # 2 回目は何も運ばない


def test_empty_listing_never_deletes_and_bad_content_is_not_stored(two):
    primary, replica, cl, at = two
    keep = put(replica, png(seed=5))
    assert replication_files.sync_images(cl)["deleted"] == 0
    assert (replica / "artifacts" / "images" / keep).exists()      # 正本の置き場が空でも写しを空にしない

    class Liar(type(cl)):
        def post(self, path, payload):
            if path.endswith("/files/images"):
                return {"files": [{"name": f"{'0' * 64}.png", "data": base64.b64encode(b"x").decode()}]}
            return super().post(path, payload)

    put(primary, png(seed=6))
    out = replication_files.sync_images(Liar())
    assert out["fetched"] == 0 and not (replica / "artifacts" / "images" / f"{'0' * 64}.png").exists()


def test_image_batch_refuses_names_outside_the_rule(two):
    primary, replica, cl, at = two
    ok = put(primary, png(seed=1))
    (primary / "secret.txt").write_text("x")
    with at(primary):
        got = replication_files.image_batch(["../secret.txt", "a.png", ok])
    assert [f["name"] for f in got] == [ok]


def test_fetch_state_sends_only_changed_keys_and_removes_gone_ones(two):
    primary, replica, cl, at = two
    with at(primary):
        polling.apply_remote({f"rss:u{i}": {"etag": f"e{i}", "interval": 30} for i in range(5)}, [])
        writer.flush("test")
    first = replication_files.sync_state(cl)
    writer.flush("test")
    assert first["keys"] == 5
    with at(replica):
        assert polling.get("rss:u3")["etag"] == "e3"
    with at(primary):
        polling.apply_remote({"rss:u1": {"etag": "NEW", "interval": 60}}, ["rss:u4"])
        writer.flush("test")
        before = {f"rss:u{i}": {"etag": f"e{i}", "interval": 30} for i in range(5)}      # 写しが持っている形
        diff = replication_files.state_diff({"fetch_state": {k: replication_files._sha(v) for k, v in before.items()}})
    assert list(diff["fetch_state"]["changed"]) == ["rss:u1"] and diff["fetch_state"]["removed"] == ["rss:u4"]      # 変わった物だけ
    second = replication_files.sync_state(cl)
    writer.flush("test")
    assert second["keys"] == 2
    with at(replica):
        assert polling.get("rss:u1")["etag"] == "NEW" and polling.get("rss:u4") == {}
    assert replication_files.sync_state(cl)["keys"] == 0      # 揃えば何も書かない


def test_usage_never_goes_down_and_takes_the_larger_side(two):
    primary, replica, cl, at = two
    with at(primary):
        llm._write({**llm._fresh(), "prep": 40, "gist": 7, "spare_used": 3})
        writer.flush("test")
    with at(replica):
        llm._write({**llm._fresh(), "prep": 10, "gist": 20})
        writer.flush("test")
    assert replication_files.sync_state(cl)["usage"] == 1
    with at(replica):
        raw = llm._read()
        assert (raw["prep"], raw["gist"], raw["spare_used"]) == (40, 20, 3)      # 項目ごとに大きい方（減らない）
    assert replication_files.sync_state(cl)["usage"] == 0      # 揃えば変えない
    with at(replica):
        assert llm.adopt_usage({"day": "2000-01-01", "prep": 999}) is False      # 古い日の集計は採らない


def test_connector_usage_takes_the_larger_side_on_the_same_day(two):
    primary, replica, cl, at = two
    day = connectors.today()
    with at(replica):
        connectors.apply_remote({"c1": {"usage": {"day": day, "items": 50, "bytes": 5, "requests": 1}}}, [])
        n = connectors.apply_remote({"c1": {"usage": {"day": day, "items": 20, "bytes": 9, "requests": 0}, "etag": "x"}}, [])
        writer.flush("test")
        assert n == 1 and connectors._states()["c1"]["usage"] == {"day": day, "items": 50, "bytes": 9, "requests": 1}


def test_muted_and_station_are_config_docs(two):
    assert {"muted", "station"} <= set(replication.CONFIGS)
    assert set(replication.SIMPLE_DOCS) <= set(replication.CONFIGS)
    assert all(n in replication._CONFIG_FILES for n in ("muted", "station"))      # noqa: SLF001
