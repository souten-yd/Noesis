"""目的: 取得先の管理の一覧は、gzip と ETag で送り（変わりなければ 304）、詳細は同じ行を返す。
根拠: 2026-12-25 の計測で、一覧は約 900KB を圧縮せずに毎回送っていた。詳細は全件を組み立ててから 1 件を探していた。
"""
from __future__ import annotations


def test_manage_list_is_compressed_and_revalidated(client):
    """目的: 一覧の中身はそのまま・gzip・ETag で 304。詳細の行は一覧の行と同じ。根拠: 上の冒頭。"""
    first = client.get("/api/v1/news/sources/manage", headers={"Accept-Encoding": "gzip"})
    assert first.status_code == 200 and first.headers["content-encoding"] == "gzip" and first.headers["etag"]
    items = first.json()["items"]
    assert items and first.json()["groups"]
    again = client.get("/api/v1/news/sources/manage", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and not again.content
    key = items[-1]["key"]
    detail = client.get("/api/v1/news/sources/manage/detail", params={"key": key}).json()
    assert detail["item"]["key"] == key and detail["item"].keys() == items[-1].keys()
    assert client.get("/api/v1/news/sources/manage/detail", params={"key": "rss:https://example.com/none"}).status_code == 404
