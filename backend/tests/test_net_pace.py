"""同じホストへの取得の間隔（net._wait_turn）。

目的と根拠: 同期の取得 2 つ（http_get・http_get_conditional）に同じ順番取りが重複していた（2026-12-01 の重複の点検）。
1 つにまとめ、時計の巻き戻りに影響されない monotonic で測る。予約してから待つので、同時に来ても間が詰まらない。
"""
import threading

from qnapnewshub import net


def test_same_host_waits_and_other_host_does_not(monkeypatch):
    slept = []
    monkeypatch.setattr(net.time, "sleep", lambda s: slept.append(round(s, 1)))
    clock = [1000.0]
    monkeypatch.setattr(net.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(net, "_last_call", {})
    net._wait_turn("a.example", 2.0)  # noqa: SLF001
    net._wait_turn("b.example", 2.0)  # noqa: SLF001
    assert slept == []                      # 初めてのホストは待たない
    net._wait_turn("a.example", 2.0)  # noqa: SLF001
    net._wait_turn("a.example", 2.0)  # noqa: SLF001
    assert slept == [2.0, 4.0]              # 予約して並ぶ（同時に来ても 2 秒ずつ空く）


def test_wait_is_capped(monkeypatch):
    slept = []
    monkeypatch.setattr(net.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(net, "_last_call", {"a.example": net.time.monotonic()})
    net._wait_turn("a.example", 60.0)  # noqa: SLF001
    assert slept == [10]


def test_both_sync_getters_use_the_one_turn(monkeypatch):
    called = []
    monkeypatch.setattr(net, "_wait_turn", lambda host, pace: called.append((host, pace)))

    async def fake_bytes(url, timeout=30):
        return b"ok"

    async def fake_cond(url, **kw):
        return 200, {}, b"ok"

    monkeypatch.setattr(net, "aget_bytes", fake_bytes)
    monkeypatch.setattr(net, "aget_conditional", fake_cond)
    out = []
    t = threading.Thread(target=lambda: out.append((net.http_get("https://a.example/x", pace=1.5), net.http_get_conditional("https://a.example/y", pace=3))))
    t.start()
    t.join()
    assert called == [("a.example", 1.5), ("a.example", 3)]
    assert out[0][0] == b"ok"
