"""目的: 取った後の仕事（画像・下ごしらえ・まとめ）が取得と切り離され、(1) 長引いても次の取得が始まる (2) 後の仕事は 1 本だけで、待っている回はまとめて片づく
(3) 停止の合図で止まる (4) 手動の更新は後の仕事の結果まで返す (5) 取得か後の仕事の最中は「手を出さない」目印が立つ、こと。
ロゴの判定が、毎回の全件の数え直しをやめても同じ画像を外すこと。

根拠: 2026-12-25 高速化（本番の実測で、取得の 1 回が最大 2,781 秒・QNAP 5,969 秒。後の仕事を待つ間、次のフィード取得が始まらなかった）。
ロゴは毎回 image_url の GROUP BY の全件（QNAP で 1 日 450 秒）だった。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from noesis import images, service, sources, writer
from noesis import db as news_db
from noesis.db import NewsItem
from tests.test_news import add


def _feed(monkeypatch):
    n = [0]

    async def fetch():
        n[0] += 1
        return [{"kind": "news", "source": "S", "source_key": "s", "title": f"t{n[0]}", "url": f"https://a.test/{n[0]}", "summary": "x",
                 "published_at": datetime(2026, 12, 25, tzinfo=timezone.utc)}]

    async def no_images(ids):
        return {}

    monkeypatch.setattr(sources, "build_sources", lambda cfg, channels=None: [sources.Source("s", "S", "news", fetch)])
    monkeypatch.setattr(images, "fill", no_images)


def test_fetch_continues_while_after_work_is_slow_and_batches_are_merged(monkeypatch):
    _feed(monkeypatch)
    seen: list[list[str]] = []
    active = [0, 0]      # いま・最大

    async def main():
        release = asyncio.Event()

        async def slow(batches):
            active[0] += 1
            active[1] = max(active)
            seen.append([i["title"] for b in batches for i in b["changed"]])
            await release.wait()
            active[0] -= 1
            return service._no_after()      # noqa: SLF001

        monkeypatch.setattr(service, "_after_save", slow)
        for _ in range(3):
            got = await service.refresh(force=True, wait=False)
            assert got["started"] and got["new"] == 1 and got["after"] is None
            await asyncio.sleep(0)
        assert service._running.locked() and not service.status()["running"]      # noqa: SLF001  取得は終わり、後の仕事の最中
        release.set()
        await service._worker      # noqa: SLF001
        assert not service._running.locked()      # noqa: SLF001

    asyncio.run(main())
    assert seen == [["t1"], ["t2", "t3"]] and active[1] == 1


def test_manual_refresh_returns_after_info_and_stop_cancels(monkeypatch):
    _feed(monkeypatch)

    async def done(batches):
        return {"gist": {"done": 0, "error": ""}, "prep": {"done": 7, "calls": 1, "error": ""}}

    monkeypatch.setattr(service, "_after_save", done)
    got = asyncio.run(service.refresh(force=True))
    assert got["after"]["prep"]["done"] == 7 and service.status()["last"]["prep"]["done"] == 7

    async def stopping():
        async def forever(batches):
            await asyncio.sleep(60)

        monkeypatch.setattr(service, "_after_save", forever)
        await service.refresh(force=True, wait=False)
        await asyncio.sleep(0)
        await service.stop()
        assert service._worker.done() and not service._queue and not service._running.locked()      # noqa: SLF001

    asyncio.run(stopping())


def _image(item_id: int) -> str | None:
    writer.flush("test")
    with news_db.session() as db:
        return db.get(NewsItem, item_id).image_url


def test_logo_added_after_the_daily_full_scan_is_still_dropped():
    logo = "https://f.test/logo.png"
    a = add("https://f.test/1", title="a", image=logo)
    assert images.drop_logos() == 0      # 1 件だけ。この回が全件の数え直し
    b = add("https://f.test/2", title="b", image=logo)      # 後から増えた行は、id が前回より大きい
    assert images.drop_logos() == 2
    assert _image(a) is None and _image(b) is None
    c = add("https://g.test/1", title="c", image=None)
    d = add("https://g.test/2", title="d", image=None)
    writer.flush("test")
    assert images.drop_logos() == 0
    late = "https://g.test/logo.png"      # 前からある行に後から付いた画像（まだ書いていない）
    for i in (c, d):
        writer.get().patch_item(i, set={"image_url": late, "image_tried": True})
    assert images.drop_logos({c: late, d: late}) == 0      # まだ DB に無い
    writer.flush("test")
    assert images.drop_logos() == 2 and _image(c) is None
