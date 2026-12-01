"""同期の画面（段 R4）が読む API の単体の試験: state・banner・要対応の行・既読。

目的: ①state が世代・cluster_id・seq・floor・送り箱・diverged の置き場と期限を返す ②banner は役割と書き込みの止めだけ（機密なし）③正本に長く届かない写しだけ要対応に出る（届けば消える・正本は出さない）
④既読（DELETE /replication/notice）で知らせが消え、診断の 60 秒の覚えも捨てる。根拠: docs/REPLICATION.md 15 章・R4、AGENTS.md「異常が起きたらそれを見つける診断を足す」「要対応の印は常に出す」。
"""
from __future__ import annotations

import os
import time

from noesis import diagnostics, replica, replication, replication_switch as sw


def test_state_has_the_expert_numbers_and_diverged_dirs(isolated_data):
    replication.save({"role": "primary", "cluster_id": "c-1", "epoch": 3})
    d = replica.rep_dir() / "diverged-20261201T000000-000001"
    d.mkdir()
    old = time.time() - 10 * 86400
    os.utime(d, (old, old))
    st = sw.state()
    assert st["role"] == "primary" and st["epoch"] == 3
    me = st["me"]
    assert me["cluster_id"] == "c-1" and me["floor"] >= 1 and me["latest"] >= 1 and me["outbox"]["pending"] == 0 and me["platform"] in ("linux", "qnap") and me["name"]
    (item,) = st["diverged"]
    assert item["name"].startswith("diverged-") and item["at"] < item["expires"] and item["path"] == f"replication/{d.name}"
    assert st["switching"] is False and st["unreachable_seconds"] == 0


def test_banner_is_minimal_and_follows_role_and_fence(isolated_data):
    replication.save({"role": "replica", "cluster_id": "c-1", "epoch": 1})
    b = sw.banner()
    assert b["role"] == "replica" and b["fence"] is None and set(b) == {"role", "fence", "switching", "phase", "my_platform", "my_name", "peer_platform", "peer_name", "pending"}
    replication.save({"role": "primary", "fence": {"kind": "switch", "until": time.time() + 60}})
    assert sw.banner()["fence"] == "switch"
    replication.save({"fence": {"kind": "switch", "until": time.time() - 1}})      # 期限切れは止めていない
    assert sw.banner()["fence"] is None


def test_unreachable_primary_shows_only_on_a_replica_and_clears(isolated_data, monkeypatch):
    replication.save({"role": "replica", "cluster_id": "c-1", "epoch": 1})
    monkeypatch.setitem(sw._rt, "peer", None)
    monkeypatch.setitem(sw._rt, "primary_ok", time.monotonic() - 400)
    lines = sw.attention()
    assert any("届いていません" in x and "自動で正本になります" in x for x in lines)
    monkeypatch.setitem(sw._rt, "peer", {"role": "primary", "cluster_id": "c-1"})      # 届いた
    assert not any("届いていません" in x for x in sw.attention())
    monkeypatch.setitem(sw._rt, "peer", None)
    monkeypatch.setitem(sw._rt, "primary_ok", time.monotonic() - 60)      # まだ短い
    assert not any("届いていません" in x for x in sw.attention())
    replication.save({"role": "primary"})      # 正本は、写しが落ちていても責めない
    monkeypatch.setitem(sw._rt, "primary_ok", time.monotonic() - 4000)
    assert sw.attention() == []


def test_dismiss_notice_clears_the_line_and_the_diag_cache(isolated_data):
    replication.save({"role": "primary", "cluster_id": "c-1", "epoch": 2})
    sw._notice("相手の Noesis に届かないため、この Noesis が正本になりました（世代 2）")  # noqa: SLF001
    assert sw.attention()
    diagnostics._notice_cache.update(at=time.monotonic(), value={"message": "古い", "items": []})  # noqa: SLF001
    sw.dismiss_notice()
    diagnostics.forget_notice()
    assert sw.attention() == [] and diagnostics._notice_cache["value"] is None  # noqa: SLF001
