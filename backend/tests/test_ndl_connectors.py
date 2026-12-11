"""目的: connector `ndl_catalog`（P0）・`ndl_text`（P1）・汎用の続き（cursor）・ページの画像（IIIF）の動きを、NDL へ出ずに確かめる（connectors._http を模擬）。
  ①書誌: 対象だけが分野 books へ「書誌だけ」で入り（区分・meta・分類）、2 回流しても増えない（冪等）。ファイルを NN の順に進み、404 で月の終わり、次の月の 01 を探す
  ②汎用の続き: 位置は state の cursor に残り、1 回の行数の上限で止まっても次の実行が続きから進む（more）。interval でなく resume のあとに走る
  ③全文: 優先度の高い順（pin が先）・layouttext → 無ければ fulltext・403 は「全文なし」と記録して再試行しない・生の ZIP を原本の置き場へ・stage が P1・本文は検索できる
  ④礼儀: 専用の User-Agent（Noesis-fetcher/<版>・連絡先なし）・1 日の冊数の上限・429/5xx は待ちを残し、3 回続いたらその日は止める
  ⑤ページの画像: 置き場にあれば通信しない・無ければ IIIF から 1 枚だけ取って溜める・connector が切なら取らない・連携の鍵だけ。
根拠: 計画 docs/PLAN-knowledge-atlas.md §4.1〜4.4・§10、AGENTS.md 絶対ルール 7・「外の取得は礼儀」、利用者の指示（2026-12-11・NDL への出は動作確認の 5 リクエストまで）。
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from noesis import __version__, auth, conn_ndl, connectors, ndl_store, net
from noesis.knowledge import access, pool, registry
from tests import ndl_fixture as F
from tests.test_connectors import enable, fresh, run  # noqa: F401  (fresh は autouse の fixture)

JPEG = b"\xff\xd8\xff\xe0" + b"j" * 50
CAT = "https://dl.ndl.go.jp/static/files/dataset/dataset_202602_t_internet_"


@pytest.fixture(autouse=True)
def _clean_pool():
    """分野の DB の接続は pool が覚える（試験ごとの置き場を取り違えない）。ページの取得の状態・needs の覚えも試験ごとに捨てる。"""
    from noesis import atlas, conn_ndl as cn

    pool.close_all()
    atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001
    cn._inflight.clear()  # noqa: SLF001
    cn._page_last.clear()  # noqa: SLF001
    yield
    pool.close_all()


def fake_ndl(routes: dict, calls: list):
    """connectors._http の模擬。routes: {URL の前方一致: (status, headers, bytes) か 呼び出しごとの列}。ua を記録する。"""
    async def _http(url, *, params, headers, accept, max_bytes, ua=None):
        calls.append({"url": url, "ua": ua, "headers": headers})
        for prefix, hit in routes.items():
            if url.startswith(prefix):
                if isinstance(hit, list):
                    hit = hit.pop(0) if len(hit) > 1 else hit[0]
                if isinstance(hit, Exception):
                    raise hit
                return hit
        raise AssertionError(f"模擬に無い URL: {url}")
    return _http


def books_docs() -> dict[str, dict]:
    with pool.acquire("books", pool.PUBLIC) as (idx, _b):
        return {r["ident"]: r for r in idx.execute("SELECT * FROM docs")}


def meta_of(ident: str) -> dict:
    return json.loads(books_docs()[ident]["meta"])


def seed(monkeypatch, calls=None, extra=None, head=True):
    """書誌の 01 を 1 ファイル分流して P0 の文書を作る。"""
    calls = calls if calls is not None else []
    zbody = F.dataset_zip(extra or [], head=head)
    monkeypatch.setattr(connectors, "_http", fake_ndl({CAT + "01.zip": (200, {}, zbody), CAT + "02.zip": (404, {}, b"")}, calls))
    enable("ndl_catalog")
    res = run(connectors.run_one("ndl_catalog"))
    return res, calls


# ---- ① 書誌 ----

def test_catalog_run_creates_book_only_docs_idempotently(monkeypatch):
    """対象の本だけが入り、区分は公開・AI 可。保護期間満了だけ全文を持てる印（store_fulltext）。分類（ndc・field）が news DB に入る。2 回流しても増えない。"""
    extra = [F.tsv_line("3001", "許諾の工学書", "540", rights="許諾"), F.tsv_line("3002", "裁定の理学書", "420", rights="裁定"), F.tsv_line("3003", "歴史書", "210")]
    cfg = connectors.load()
    cfg["connectors"]["ndl_catalog"]["settings"]["ndc_prefixes"] = ["4", "5"]
    connectors.save(cfg)
    res, calls = seed(monkeypatch, extra=extra)
    assert res["ran"] and res["count"] >= 3 and not res["error"] and res["more"] is True
    docs = books_docs()
    assert "ndl:3001" in docs and "ndl:3002" in docs and "ndl:3003" not in docs and "ndl:14606683" not in docs      # 対象の NDC（4・5 類）だけ
    pd = next(r for i, r in docs.items() if json.loads(r["meta"])["rights"] == "保護期間満了")
    assert pd["store_fulltext"] == 1 and pd["sensitivity"] == "public" and pd["ai_use"] == "allowed" and pd["kind"] == "book"
    for ident in ("ndl:3001", "ndl:3002"):
        assert docs[ident]["store_fulltext"] == 0 and docs[ident]["sensitivity"] == "public" and docs[ident]["ai_use"] == "allowed"
        assert docs[ident]["body_chars"] == 0
    assert meta_of("ndl:3001")["stage"] == "P0" and meta_of("ndl:3001")["rights"] == "許諾"
    assert all(c["ua"] == f"Noesis-fetcher/{__version__}" for c in calls)      # 専用の User-Agent（連絡先なし）
    from sqlalchemy import select

    from noesis import db as news_db
    from noesis.db import DocClass

    with news_db.session() as db:
        classes = {(r.doc_ident, r.scheme, r.code) for r in db.scalars(select(DocClass))}
    assert ("ndl:3001", "field", "electrical") in classes and ("ndl:3001", "field", "electrical.electrical_applications") not in classes and ("ndl:3002", "field", "physics") in classes and ("ndl:3001", "ndc", "540") in classes
    n = len(docs)
    connectors.clear_cursor("ndl_catalog")
    again = run(connectors.run_one("ndl_catalog"))
    assert again["ran"] and len(books_docs()) == n and again["count"] == 0      # 同じ PID は更新だけ（中身が同じなら何も書かない）


def test_catalog_cursor_walks_files_until_404_then_probes_next_month(monkeypatch):
    """ファイルを NN の順に進み、404 で月の終わり。取り終えたあとは次の月の 01 を Range の GET で 1 回だけ探す（無ければ何もしない）。位置は state の cursor に残る。"""
    res, calls = seed(monkeypatch)
    assert connectors.cursor_of("ndl_catalog") == {"month": "202602", "nn": 2, "row": 0}
    nxt = {"https://dl.ndl.go.jp/static/files/dataset/dataset_202603_t_internet_01.zip": (404, {}, b"")}
    monkeypatch.setattr(connectors, "_http", fake_ndl({CAT + "02.zip": (404, {}, b""), **nxt}, calls))
    res2 = run(connectors.run_one("ndl_catalog"))
    assert res2["ran"] and connectors.cursor_of("ndl_catalog")["done"] == "202602" and res2["more"] is False
    n0 = len(calls)
    res3 = run(connectors.run_one("ndl_catalog"))
    assert len(calls) == n0 + 1 and calls[-1]["url"].endswith("dataset_202603_t_internet_01.zip") and calls[-1]["headers"] == {"Range": "bytes=0-0"} and "取り終え" in res3["note"]
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://dl.ndl.go.jp/static/files/dataset/dataset_202603_t_internet_01.zip": (206, {}, b"P")}, calls))
    res4 = run(connectors.run_one("ndl_catalog"))
    assert connectors.cursor_of("ndl_catalog") == {"month": "202603", "nn": 1, "row": 0, "done": None} or connectors.cursor_of("ndl_catalog")["month"] == "202603"
    assert res4["more"] is True


def test_generic_cursor_resumes_within_a_file_and_uses_resume_not_interval(monkeypatch):
    """1 回の行数の上限（rows_per_run）で止まっても、位置（nn・row）が残り、次の実行が続きから進む。続きがあるあいだは interval でなく resume_at から。"""
    extra = [F.tsv_line(str(5000 + i), f"電気の本 {i}", "540") for i in range(250)]
    cfg = connectors.load()
    cfg["connectors"]["ndl_catalog"]["settings"]["rows_per_run"] = 100
    connectors.save(cfg)
    res, calls = seed(monkeypatch, extra=extra)
    cur = connectors.cursor_of("ndl_catalog")
    assert cur["nn"] == 1 and cur["row"] > 0 and res["more"] is True and 90 < len(books_docs()) <= 100      # 100 行（見本に同じ PID が 2 回出る行があるので、重複を除くと少し減る）
    st = connectors.state("ndl_catalog")
    assert st["more"] is True and st["resume_at"] > time.time() and not connectors.due("ndl_catalog")      # すぐには走らない
    assert connectors.due("ndl_catalog", now=st["resume_at"] + 1)
    for _ in range(4):
        run(connectors.run_one("ndl_catalog"))
        if connectors.cursor_of("ndl_catalog").get("nn") == 2:
            break
    assert connectors.cursor_of("ndl_catalog")["nn"] == 2
    assert sum(1 for i in books_docs() if i.startswith("ndl:5")) >= 250 and "ndl:5249" in books_docs()
    connectors.state("ndl_catalog").pop("more")
    connectors.state("ndl_catalog")["last_run_at"] = time.time()
    assert not connectors.due("ndl_catalog")      # more が無ければ interval（既存の動き）


def test_existing_connectors_are_not_touched_by_cursor():
    """既存の connector（arxiv_api など）は cursor を使わず、state の自前の項目をそのまま持つ。cursor は別の名前（"cursor"）で、無ければ空。"""
    assert connectors.cursor_of("arxiv_api") == {}
    connectors.state("arxiv_api")["last_rss_ok"] = "x"
    connectors.set_cursor("arxiv_api", pos=3)
    assert connectors.state("arxiv_api")["last_rss_ok"] == "x" and connectors.cursor_of("arxiv_api") == {"pos": 3}
    connectors.set_cursor("arxiv_api", pos=None)
    assert connectors.cursor_of("arxiv_api") == {}


def test_catalog_does_not_overwrite_books_that_have_text(monkeypatch):
    """P1 以上の文書は、書誌の再取り込みで上書きしない（本文を消さない）。「全文なし」の記録も残る。"""
    extra = [F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542")]
    seed(monkeypatch, extra=extra, head=False)
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({conn_ndl.LAYOUT_URL.format(pid=F.PID): (200, {}, F.layout_zip())}, calls))
    enable("ndl_text")
    res = run(connectors.run_one("ndl_text"))
    assert res["ran"] and meta_of(f"ndl:{F.PID}")["stage"] == "P1"
    connectors.clear_cursor("ndl_catalog")
    monkeypatch.setattr(connectors, "_http", fake_ndl({CAT + "01.zip": (200, {}, F.dataset_zip(extra, head=False)), CAT + "02.zip": (404, {}, b"")}, calls))
    run(connectors.run_one("ndl_catalog"))
    assert meta_of(f"ndl:{F.PID}")["stage"] == "P1" and books_docs()[f"ndl:{F.PID}"]["n_chunks"] == 2


# ---- ③④ 全文 ----

def test_text_run_picks_pinned_first_saves_zip_and_makes_p1(monkeypatch):
    """優先度の高い順（pin した本が先）に layouttext を取り、生の ZIP を置き場へ・本文・目次・OCR の質を文書へ・stage を P1 に。本文は検索できる。専用の UA で、礼儀の間隔を数える。"""
    from noesis import atlas

    seed(monkeypatch, head=False, extra=[F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542"), F.tsv_line("7777", "別の電気の本", "540")])
    atlas.record_demand(["ndl:7777"], "pin")
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({conn_ndl.LAYOUT_URL.format(pid="7777"): (200, {}, F.layout_zip("7777")), conn_ndl.LAYOUT_URL.format(pid=F.PID): (200, {}, F.layout_zip())}, calls))
    cfg = connectors.load()
    cfg["connectors"]["ndl_text"]["settings"]["books_per_run"] = 1
    connectors.save(cfg)
    enable("ndl_text")
    res = run(connectors.run_one("ndl_text"))
    assert res["ran"] and [c["url"] for c in calls] == [conn_ndl.LAYOUT_URL.format(pid="7777")] and calls[0]["ua"] == f"Noesis-fetcher/{__version__}" and res["more"] is True
    m = meta_of("ndl:7777")
    assert m["stage"] == "P1" and m["text_format"] == "layouttext/1" and m["koma_count"] == 2 and m["ocr"]["geta_ratio"] > 0 and m["toc"][1]["title"] == "第一編變壓器" and m["text_status"] == "ok" and m["koma_count"] == 2 and m["priority"] > 0 and m["error"] == {}
    assert meta_of(f"ndl:{F.PID}")["stage"] == "P0"      # 1 回 1 冊
    assert ndl_store.read("7777", "layout.zip") == F.layout_zip("7777")      # 生の ZIP をそのまま
    hits = access.search(pool.PUBLIC, "鐵心のある場合", shards=["books"], deep=True)["hits"]
    assert any(h["doc"]["ident"] == "ndl:7777" for h in hits)
    doc = access.get_document(pool.PUBLIC, "books", books_docs()["ndl:7777"]["id"], body=True)["doc"]
    assert doc["n_chunks"] == 2 and "〓" in doc["body"]["text"] and "ndl:7777" in {h["doc"]["ident"] for h in hits}
    assert "目次" in doc["abstract"] and meta_of("ndl:7777")["attribution"].startswith("出典: 国立国会図書館")
    run(connectors.run_one("ndl_text"))
    assert meta_of(f"ndl:{F.PID}")["stage"] == "P1"


def test_text_403_is_recorded_as_no_fulltext_and_never_retried(monkeypatch):
    """403（This PID is not allowed）は「全文なし」と記録し、fulltext も試さず、次の回でも取りに行かない。"""
    seed(monkeypatch, head=False, extra=[F.tsv_line("953452", "取れない本", "540")])
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://lab.ndl.go.jp/dl/api/book/": (403, {}, b"This PID is not allowed")}, calls))
    enable("ndl_text")
    run(connectors.run_one("ndl_text"))
    assert [c["url"] for c in calls if "953452" in c["url"]] == [conn_ndl.LAYOUT_URL.format(pid="953452")]      # fulltext へ進まない
    m = meta_of("ndl:953452")
    assert m["stage"] == "P0" and m["text_status"] == "no_fulltext" and m["error"]["code"] == 403 and "403" in m["error"]["reason"] and m["error"]["tries"] == 1
    n = len(calls)
    run(connectors.run_one("ndl_text"))
    assert not [c for c in calls[n:] if "953452" in c["url"]]      # 再試行しない


def test_text_falls_back_to_fulltext_when_layout_is_404(monkeypatch):
    """layouttext が 404 なら fulltext の座標つき JSON から本文を作る（text_format = fulltext/1）。"""
    seed(monkeypatch, head=False, extra=[F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542")])
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({conn_ndl.LAYOUT_URL.format(pid=F.PID): (404, {}, b""), conn_ndl.FULLTEXT_URL.format(pid=F.PID): (200, {}, F.fulltext_zip())}, calls))
    enable("ndl_text")
    run(connectors.run_one("ndl_text"))
    m = meta_of(f"ndl:{F.PID}")
    assert m["stage"] == "P1" and m["text_format"] == "fulltext/1" and m["ocr"]["conf_mean"] is None and ndl_store.read(F.PID, "fulltext.zip") is not None


def test_text_backoff_exponential_then_halts_the_day_after_three(monkeypatch):
    """429・5xx は待ちを残して止め（指数）、3 回続いたらその日は止める。成功すれば数え直す。待ちのあいだは次の実行（resume）へ回る。"""
    seed(monkeypatch, head=False, extra=[F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542")])
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({conn_ndl.LAYOUT_URL.format(pid=F.PID): (429, {}, b"slow down")}, calls))
    enable("ndl_text")
    waits = []
    for _ in range(3):
        res = run(connectors.run_one("ndl_text"))
        waits.append(connectors.cursor_of("ndl_text").get("backoff_until"))
        assert res["ran"] and not res["error"]
    cur = connectors.cursor_of("ndl_text")
    assert cur["fail_streak"] == 3 and cur["halt_day"] == connectors.today()
    assert len(calls) == 3 and meta_of(f"ndl:{F.PID}")["stage"] == "P0"      # 失敗は「全文なし」にしない
    assert connectors.state("ndl_text").get("more") is None      # 止めた日は続きを予約しない
    run(connectors.run_one("ndl_text"))
    assert len(calls) == 3      # 止まっている日は通信しない
    cfg = connectors.load()
    assert cfg["connectors"]["ndl_text"]["settings"]["backoff_seconds"] == 60


def test_text_backoff_sets_exponential_wait_and_resets_on_success(monkeypatch):
    """1 回目は backoff_seconds・2 回目は 2 倍の待ち（上限 30 分）を resume に入れる。成功したら streak は 0。"""
    seed(monkeypatch, head=False, extra=[F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542")])
    calls: list = []
    answers = [(503, {}, b""), (503, {}, b""), (200, {}, F.layout_zip())]
    monkeypatch.setattr(connectors, "_http", fake_ndl({conn_ndl.LAYOUT_URL.format(pid=F.PID): answers}, calls))
    enable("ndl_text")
    t0 = time.time()
    run(connectors.run_one("ndl_text"))
    st = connectors.state("ndl_text")
    assert st["more"] and 55 < st["resume_at"] - t0 < 75 and connectors.cursor_of("ndl_text")["fail_streak"] == 1
    run(connectors.run_one("ndl_text"))
    assert 115 < connectors.state("ndl_text")["resume_at"] - t0 < 140 and connectors.cursor_of("ndl_text")["fail_streak"] == 2
    run(connectors.run_one("ndl_text"))
    assert connectors.cursor_of("ndl_text")["fail_streak"] == 0 and meta_of(f"ndl:{F.PID}")["stage"] == "P1"


def test_text_daily_book_limit_and_network_error(monkeypatch):
    """1 日の冊数の上限（daily_items）に達したら止まる。接続の失敗も 5xx と同じ扱い（待ちを残す・文書は変えない）。"""
    seed(monkeypatch, head=False, extra=[F.tsv_line(str(8000 + i), f"電気の本 {i}", "540") for i in range(5)])
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://lab.ndl.go.jp/dl/api/book/layouttext/": (200, {}, F.layout_zip())}, calls))
    enable("ndl_text", daily_items=2)
    run(connectors.run_one("ndl_text"))
    run(connectors.run_one("ndl_text"))
    assert len(calls) == 2 and sum(1 for r in books_docs().values() if json.loads(r["meta"]).get("stage") == "P1") == 2
    gate = connectors.gate("ndl_text")
    assert not gate[0] and "予算" in gate[1]


def test_text_network_error_is_transient(monkeypatch):
    seed(monkeypatch, head=False, extra=[F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542")])
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://lab.ndl.go.jp/": net.NetError("接続できません")}, []))
    enable("ndl_text")
    res = run(connectors.run_one("ndl_text"))
    assert res["ran"] and connectors.cursor_of("ndl_text")["fail_streak"] == 1 and meta_of(f"ndl:{F.PID}")["text_status"] == "queued"


def test_library_over_quota_stops_connectors(monkeypatch):
    """分野 books の DB が容量の上限に達したら、両 connector は取らずに止まり、理由を残す。"""
    registry.set_limits("books", db_mb=1)
    from noesis.knowledge import quota

    monkeypatch.setattr(quota, "sizes", lambda sid: {"db_bytes": 5 * quota.MB, "artifacts_bytes": 0})
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({}, calls))
    enable("ndl_catalog")
    res = run(connectors.run_one("ndl_catalog"))
    assert res["ran"] and calls == [] and "容量の上限" in res["note"]


# ---- ⑤ ページの画像 ----

def link_client(client) -> TestClient:
    token = auth.create_token(1, "cd", scope="link", sens="public")["token"]
    c = TestClient(client.app)
    c.headers.update({"Authorization": f"Bearer {token}"})
    return c


def test_page_image_store_first_then_iiif_once(client, monkeypatch):
    """置き場にあれば通信しない・無ければ IIIF から 1 枚だけ取って溜める（2 回目は通信なし）。connector が切なら取らない。連携の鍵だけ。"""
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://dl.ndl.go.jp/api/iiif/": (200, {}, JPEG)}, calls))
    cd = link_client(client)
    assert client.get("/api/v1/knowledge/books/1025358/page/20").status_code in (401, 403)      # session の管理者でも入れない（連携の鍵だけ）
    r = cd.get("/api/v1/knowledge/books/1025358/page/20")
    assert r.status_code == 503 and calls == []      # connector が切
    enable("ndl_text")
    r = cd.get("/api/v1/knowledge/books/1025358/page/20")
    assert r.status_code == 200 and r.content == JPEG and r.headers["content-type"] == "image/jpeg" and r.headers["x-content-type-options"] == "nosniff"
    assert calls[0]["url"] == "https://dl.ndl.go.jp/api/iiif/1025358/R0000020/full/1200,/0/default.jpg" and calls[0]["ua"] == f"Noesis-fetcher/{__version__}"
    assert ndl_store.read("1025358", "page_000020.jpg") == JPEG
    assert cd.get("/api/v1/knowledge/books/1025358/page/20").content == JPEG and len(calls) == 1
    assert connectors.usage("ndl_text")["requests"] == 1 and connectors.usage("ndl_text")["bytes"] == len(JPEG)
    for bad in ("/api/v1/knowledge/books/abc/page/1", "/api/v1/knowledge/books/1025358/page/0", "/api/v1/knowledge/books/1025358/page/9999999"):
        assert cd.get(bad).status_code == 422


def test_page_image_rejects_non_jpeg_and_missing(client, monkeypatch):
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://dl.ndl.go.jp/api/iiif/1/": (404, {}, b""), "https://dl.ndl.go.jp/api/iiif/2/": (200, {}, b"<html>")}, calls))
    enable("ndl_text")
    cd = link_client(client)
    assert cd.get("/api/v1/knowledge/books/1/page/3").status_code == 404
    assert cd.get("/api/v1/knowledge/books/2/page/3").status_code == 502
    assert ndl_store.read("2", "page_000003.jpg") is None


def test_text_meta_fits_a_long_toc_within_the_meta_limit():
    """目次の長い本（本番の QNAP で 2026-12-11 に「meta が大きすぎます」で書けなかった）。meta は上限から後の段の分を空けて収め、
    章（level 2 以上）を先に残し、元の件数を toc_total に記録する。短い目次はそのまま（toc_total を付けない）。"""
    from noesis.knowledge import intake

    toc = [{"title": f"第{i}章 電氣機械の理論と設計とその應用について詳しく述べる", "koma": i, "level": 2} for i in range(1, 40)]
    toc += [{"title": f"{i}. 變壓器の鐵心と卷線の損失の計算の例とその解き方", "koma": 40 + i, "level": 3} for i in range(1, 461)]
    komas = [conn_ndl.Koma(n=1, lines=[])]
    parsed = conn_ndl.Parsed("layouttext/1", komas, {"conf_mean": 0.8, "geta_ratio": 0.01, "chars": 100}, toc)
    m = conn_ndl.text_meta({"pid": "1", "title": "t"}, parsed, "layout.zip", truncated=False, now="2026-12-12T00:00:00Z")
    assert len(json.dumps(m, ensure_ascii=False)) <= intake.META_MAX - conn_ndl.META_HEADROOM
    assert m["toc_total"] == 499 and m["toc"] and all(t["level"] <= 2 for t in m["toc"]) and m["toc"][0]["title"].startswith("第1章")
    short = conn_ndl.text_meta({"pid": "1"}, conn_ndl.Parsed("layouttext/1", komas, {"conf_mean": 0.8, "geta_ratio": 0.0, "chars": 1}, toc[:3]), "z", truncated=False, now="x")
    assert short["toc"] == toc[:3] and "toc_total" not in short


def test_text_write_failure_marks_the_book_failed_and_moves_on(monkeypatch):
    """1 冊が書けなくても列の先頭で止まらない。その本は「失敗」と記録して再試行せず、同じ回で次の本へ進む。"""
    from noesis import atlas

    seed(monkeypatch, head=False, extra=[F.tsv_line(F.PID, "電気機械変圧器及非同期機", "542"), F.tsv_line("7777", "別の電気の本", "540")])
    atlas.record_demand(["ndl:7777"], "pin")
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({conn_ndl.LAYOUT_URL.format(pid="7777"): (200, {}, F.layout_zip("7777")), conn_ndl.LAYOUT_URL.format(pid=F.PID): (200, {}, F.layout_zip())}, calls))
    real = conn_ndl.write_text

    def flaky(pid, *a, **k):
        if pid == "7777":
            raise RuntimeError("meta が大きすぎます")
        return real(pid, *a, **k)
    monkeypatch.setattr(conn_ndl, "write_text", flaky)
    enable("ndl_text")
    res = run(connectors.run_one("ndl_text"))
    assert res["ran"]
    m = meta_of("ndl:7777")
    assert m["stage"] == "P0" and m["text_status"] == "failed" and "meta が大きすぎます" in m["error"]["reason"]
    assert meta_of(f"ndl:{F.PID}")["stage"] == "P1"      # 同じ回で次の本へ
    n = len(calls)
    run(connectors.run_one("ndl_text"))
    assert not [c for c in calls[n:] if "7777" in c["url"]]      # 失敗した本は再試行しない
