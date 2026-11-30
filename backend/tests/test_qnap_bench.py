"""QNAP のベンチマーク操作（qnap_bench.py・/qnap/bench*）の試験。

目的: ①ペアリングしていなくても（token 無しで）住所だけで測れる。QNAP へ送る頭に Authorization を付けない ②記事は公開のニュース（user_id が空・重複でない・抜粋あり）から選び、
英→日の翻訳には英語の記事だけを渡す。記事が無ければ理由つきで断る ③設定は決めた項目だけ通し、数でないものは 400 ④モデルの取得は Hugging Face の https と 64 桁の SHA-256 と .gguf の名前が要る
⑤QNAP の無効のスイッチ（403 disabled）・古い版（404）は握りつぶさず理由が見える ⑥比べる表に端末・生成 tok/s・設定が出る ⑦管理者だけ ⑧結果の番号の形が正しくないものは QNAP へ送らない。
根拠: 2026-11-30 利用者「ベンチマークは LAN から QNAP を操作できるか」「LAN 内だけだし鍵なしでもいい」。QNAP の実機には触れない（本物の通信の形をした模擬サーバー）。守る資料は渡さない。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from qnapnewshub import db as news_db
from qnapnewshub import qnap_bench, qnap_machine
from qnapnewshub.db import NewsItem
from tests.conftest import CSRF_HEADERS

NOW = datetime.now(timezone.utc).replace(tzinfo=None)
RUN = {"id": "b" + "0" * 12, "label": "t", "model": "gemma.gguf", "device": "cpu", "status": "done", "effective": {"THREADS": "4"}, "started_at": 1,
       "summary": {"prompt_tps": 20.5, "gen_tps": 3.2, "seconds": 9.5, "temp_max_c": 61.0, "server_rss_peak_bytes": 1 << 30}}


class FakeBenchQnap:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.mode = "ok"
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: ANN002
                pass

            def _send(self, code, body):
                raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"null") if n else None
                path = urlsplit(self.path).path
                outer.calls.append((method, path, body, dict(self.headers)))
                if outer.mode == "disabled":
                    return self._send(403, "remote operations are disabled on this QNAP")
                if outer.mode == "old":
                    return self._send(404, "404 page not found")
                if (method, path) == ("GET", "/api/remote/bench"):
                    return self._send(200, {"runs": [RUN], "now": 2})
                if (method, path) == ("GET", "/api/remote/models"):
                    return self._send(200, [{"path": "/share/Public/gemma.gguf", "name": "gemma.gguf", "size": 5, "selected": True}])
                if (method, path) == ("POST", "/api/remote/bench"):
                    return self._send(202, {"ok": True, "id": RUN["id"], "total": len(body["tasks"])})
                if path.startswith("/api/remote/bench/"):
                    return self._send(200, RUN if method == "GET" else {"ok": True})
                if path == "/api/remote/models/download":
                    return self._send(202 if method == "POST" else 200, {"ok": True, "status": "idle"})
                self._send(404, "no")

            def do_GET(self):  # noqa: N802
                self._handle("GET")

            def do_POST(self):  # noqa: N802
                self._handle("POST")

            def do_DELETE(self):  # noqa: N802
                self._handle("DELETE")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture()
def qnap():
    f = FakeBenchQnap()
    yield f
    f.close()


def _news(title: str, summary: str, url: str, *, user_id=None, dup_of=None) -> None:
    with news_db.session() as db:
        db.add(NewsItem(kind="news", source="S", source_key="rss:s", title=title, url=url, summary=summary, published_at=NOW, fetched_at=NOW, topics="[]", user_id=user_id, dup_of=dup_of))
        db.commit()


EN = "The new open model runs on a small home server with only four threads and still answers quickly, according to the maintainers of the project today."
JA = "新しい公開モデルは、小さな家庭用サーバーでも動くことが確かめられています。さらに、小さな家庭用サーバーでも四つのスレッドだけで動き、プロジェクトの開発者によれば応答も十分に速いということです。"


def _seed() -> None:
    _news("English one", EN, "https://o.test/1")
    _news("日本語の記事", JA, "https://o.test/2")
    _news("私的な予定", EN, "https://o.test/3", user_id=7)
    _news("重複", EN, "https://o.test/4", dup_of=1)
    _news("短い", "short", "https://o.test/5")


def test_works_without_pairing_and_sends_no_token(qnap, client):
    _seed()
    assert not qnap_machine.paired()
    assert client.get("/api/v1/qnap/bench", headers=CSRF_HEADERS).status_code == 409      # 住所が無い
    assert client.post("/api/v1/qnap/bench/address", json={"url": qnap.url}, headers=CSRF_HEADERS).status_code == 200
    r = client.get("/api/v1/qnap/bench", headers=CSRF_HEADERS)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["paired"] is False and d["models"][0]["name"] == "gemma.gguf" and d["running"] is None
    row = d["table"][0]
    assert row["device"] == "cpu" and row["gen_tps"] == 3.2 and row["settings"] == {"THREADS": "4"}
    r = client.post("/api/v1/qnap/bench", json={"model": "/share/Public/gemma.gguf", "settings": {"threads": 2, "prompt_cache": False, "evil": 1}, "sets": ["short", "summary", "translate", "keywords"], "articles": 2, "label": "x"}, headers=CSRF_HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == RUN["id"]
    post = [c for c in qnap.calls if c[0] == "POST" and c[1] == "/api/remote/bench"][0]
    assert all("authorization" not in k.lower() for k in post[3])
    body = post[2]
    assert body["model"] == "/share/Public/gemma.gguf" and body["settings"] == {"threads": 2, "prompt_cache": False}
    kinds = [t["kind"] for t in body["tasks"]]
    assert kinds.count("short") == 1 and kinds.count("translate") == 1 and kinds.count("summary") == 2 and kinds.count("keywords") == 2
    sent = json.dumps(body, ensure_ascii=False)
    assert "私的な予定" not in sent and "重複" not in sent and "短い" not in sent       # 私的・重複・短すぎは渡さない
    tr = [t for t in body["tasks"] if t["kind"] == "translate"][0]
    assert tr["title"] == "English one"       # 翻訳に渡すのは英語の記事だけ


def test_no_english_article_or_no_article_is_refused_with_reason(qnap, client):
    client.post("/api/v1/qnap/bench/address", json={"url": qnap.url}, headers=CSRF_HEADERS)
    _news("日本語の記事", JA, "https://o.test/2")
    r = client.post("/api/v1/qnap/bench", json={"sets": ["translate"], "articles": 2}, headers=CSRF_HEADERS)
    assert r.status_code == 409 and "英語" in r.json()["detail"]
    r = client.post("/api/v1/qnap/bench", json={"sets": ["short"], "articles": 0}, headers=CSRF_HEADERS)
    assert r.status_code == 200      # 短い仕事だけなら記事は要らない
    assert client.post("/api/v1/qnap/bench", json={"sets": [], "articles": 1}, headers=CSRF_HEADERS).status_code in (400, 422)
    assert client.post("/api/v1/qnap/bench", json={"settings": {"threads": "many"}}, headers=CSRF_HEADERS).status_code == 400


def test_download_needs_huggingface_https_sha_and_gguf(qnap, client):
    client.post("/api/v1/qnap/bench/address", json={"url": qnap.url}, headers=CSRF_HEADERS)
    sha = "a" * 64
    good = {"url": "https://huggingface.co/x/y/resolve/main/m.gguf", "filename": "m.gguf", "sha256": sha}
    for bad in ({**good, "url": "https://example.com/m.gguf"}, {**good, "url": "http://huggingface.co/m.gguf"}, {**good, "filename": "../m.gguf"}, {**good, "filename": "m.bin1"}, {**good, "sha256": "z" * 64}):
        r = client.post("/api/v1/qnap/bench/download", json=bad, headers=CSRF_HEADERS)
        assert r.status_code in (400, 422), (bad, r.status_code)
    assert not [c for c in qnap.calls if c[1] == "/api/remote/models/download"]
    assert client.post("/api/v1/qnap/bench/download", json=good, headers=CSRF_HEADERS).status_code == 200
    sent = [c for c in qnap.calls if c[1] == "/api/remote/models/download"][0][2]
    assert sent == {"url": good["url"], "filename": "m.gguf", "sha256": sha}


def test_disabled_and_old_qnap_are_explained(qnap, client):
    client.post("/api/v1/qnap/bench/address", json={"url": qnap.url}, headers=CSRF_HEADERS)
    qnap.mode = "disabled"
    r = client.get("/api/v1/qnap/bench", headers=CSRF_HEADERS)
    assert r.status_code == 403 and "無効" in r.json()["detail"]
    qnap.mode = "old"
    r = client.get("/api/v1/qnap/bench", headers=CSRF_HEADERS)
    assert r.status_code == 404 and "v0.7.0" in r.json()["detail"]


def test_run_ids_are_validated_before_calling_qnap(qnap, client):
    client.post("/api/v1/qnap/bench/address", json={"url": qnap.url}, headers=CSRF_HEADERS)
    n = len(qnap.calls)
    for bad in ("b123", "x" * 13, "b" + "g" * 12):
        assert client.get(f"/api/v1/qnap/bench/{bad}", headers=CSRF_HEADERS).status_code in (400, 404)
    assert len(qnap.calls) == n
    assert client.get(f"/api/v1/qnap/bench/{RUN['id']}", headers=CSRF_HEADERS).json()["id"] == RUN["id"]
    assert client.delete(f"/api/v1/qnap/bench/{RUN['id']}", headers=CSRF_HEADERS).json()["ok"] is True


def test_address_must_be_a_plain_origin(client):
    for bad in ("http://u:p@host:1", "http://host:1/path", "ftp://host", "not a url"):
        assert client.post("/api/v1/qnap/bench/address", json={"url": bad}, headers=CSRF_HEADERS).status_code in (400, 422)


def test_bench_endpoints_need_admin(qnap, anon_client):
    for method, path in (("GET", "/qnap/bench"), ("POST", "/qnap/bench"), ("POST", "/qnap/bench/address"), ("POST", "/qnap/bench/download"), ("GET", f"/qnap/bench/{RUN['id']}"), ("DELETE", f"/qnap/bench/{RUN['id']}")):
        r = anon_client.request(method, "/api/v1" + path, json={} if method == "POST" else None, headers={"X-Requested-With": "NewsHub"})
        assert r.status_code in (401, 403, 422), (method, path, r.status_code)
    assert not qnap.calls


def test_module_does_not_touch_the_protected_knowledge():
    src = open(qnap_bench.__file__, encoding="utf-8").read()
    assert "knowledge" not in src.replace("守る資料（knowledge の金庫）は触らない", "").replace("このモジュールは knowledge を import しない", "")
