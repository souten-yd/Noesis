"""QNAP の機械（QnapAssistant）の追う側（qnap_machine.py・/qnap）の試験。

目的: ①番号でつなぐと token が secretbox に入り、状態・ログ・画面の API に token が出ない ②15 分ごとの同期は負荷の点を **since の差分**で取り込む（2 回目は新しい点だけ・重複しない・has_more で続ける）
③取り込んだ点が既存の loadlog の要約・書き出し（診断の「相手の負荷」と同じ形）に出る ④データの写しは中身が変わったときだけ書く ⑤更新は管理者の確認（confirm=true）が無ければ動かず、
QNAP へは固定の道（POST /api/remote/update と確認ヘッダ）だけで送る・版の指定は 1.2.3 の形だけ ⑥QNAP が 401/403/落ちているときは握りつぶさず理由が見える ⑦つなぎを解くと token も写しも消える。
根拠: 2026-11-30 利用者「QNAP の更新を外部から操作できるように。推論 PC からデータ取得や同期も。負荷計測やその結果の計測も」。QNAP の実機・GitHub には触れない（本物の通信の形をした模擬サーバー）。
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from qnapnewshub import loadlog, qnap_machine, secretbox
from tests.conftest import CSRF_HEADERS

TOKEN = "qa_" + "A" * 43      # 見本の値（本物ではない）


def _sample(t: int) -> dict:
    row = {c: 0 for c in loadlog.COLS}
    row.update(t=t, cpu_proc=2.5, cpu_mach=8.0, rss=300_000_000, mem_total=2 << 30, mem_avail=1 << 30, disk_wb=4096, queue=1, self_ms=0.1,
               extra={"llama": {"alive": True, "model": "gemma-4-e2b.gguf", "active": 1, "queued": 0, "done": 2, "pp_tps": 31.5, "gen_tps": 5.2}, "temp_c": 52.0})
    return row


class FakeQnap:
    """QnapAssistant の /api/remote/* の形を返す模擬。呼ばれた道・ヘッダを記録する。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.samples = [_sample(1_800_000_000 + 60 * i) for i in range(5)]
        self.export = {"exported_at": 1, "version": "0.6.0", "config": {"MODEL_DIR": "/share/Public"}, "models": [{"name": "m.gguf", "size": 1, "selected": True}], "recent_jobs": [], "load_recorder": {"pending_samples": 3}}
        self.update_status = 401_000      # 0 = 通す
        self.code = {"pair": 200, "load": 200}
        self.disabled = False
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: ANN002
                pass

            def _send(self, code: int, body) -> None:
                raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _auth(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {TOKEN}"

            def do_POST(self):  # noqa: N802
                if outer.disabled:
                    return self._send(403, "remote operations are disabled on this QNAP")
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                path = urlsplit(self.path).path
                outer.calls.append(("POST", path, body, dict(self.headers)))
                if path == "/api/remote/pair":
                    if outer.code["pair"] != 200:
                        return self._send(outer.code["pair"], "pairing code is invalid or expired")
                    return self._send(200, {"token": TOKEN, "id": "abc", "scopes": body.get("scopes"), "version": "0.6.0"})
                if path == "/api/remote/update":
                    if not self._auth():
                        return self._send(401, "valid token required")
                    if self.headers.get("X-Qnap-Update-Confirm") != "install":
                        return self._send(400, "missing update confirmation")
                    if outer.update_status != 401_000:
                        return self._send(outer.update_status, "an update is already in progress")
                    return self._send(200, {"ok": True, "target_version": body.get("version") or "0.7.0", "previous_version": "0.6.0", "status": "starting"})
                self._send(404, "no")

            def do_GET(self):  # noqa: N802
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                outer.calls.append(("GET", u.path, q, dict(self.headers)))
                if u.path == "/api/remote/enabled":
                    return self._send(200, {"enabled": not outer.disabled})
                if outer.disabled:
                    return self._send(403, "remote operations are disabled on this QNAP")
                if not self._auth():
                    return self._send(401, "valid token required")
                if u.path == "/api/remote/load":
                    if outer.code["load"] != 200:
                        return self._send(outer.code["load"], "boom")
                    since, limit = int(q.get("since", ["0"])[0]), int(q.get("limit", ["2000"])[0])
                    rows = [r for r in outer.samples if r["t"] > since]
                    more = len(rows) > limit
                    rows = rows[:limit]
                    return self._send(200, {"samples": rows, "latest": rows[-1]["t"] if rows else since, "has_more": more, "interval": 60, "now": 1_800_001_000, "recorder": {"flush_minutes": 60, "pending_samples": 3, "disk_bytes": 1000}})
                if u.path == "/api/remote/export":
                    return self._send(200, outer.export)
                if u.path == "/api/remote/update":
                    return self._send(200, {"current_version": "0.6.0", "previous_version": "0.5.14", "status": "idle", "latest_version": "0.7.0", "available": "check" in q})
                self._send(404, "no")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture()
def qnap():
    f = FakeQnap()
    yield f
    f.close()


def _pair(f: FakeQnap) -> dict:
    return qnap_machine.pair(f.url, "123456", "dev-pc")


def test_pair_stores_token_in_secretbox_and_never_shows_it(qnap):
    st = _pair(qnap)
    assert st["paired"] and st["enabled"] and st["scopes"] == ["read", "update"]
    assert secretbox.get_secret("qnap_token") == TOKEN
    shown = json.dumps(st) + json.dumps(qnap_machine.public_status()) + (qnap_machine._dir() / "state.json").read_text()  # noqa: SLF001
    assert TOKEN not in shown and "A" * 40 not in shown
    body = qnap.calls[0][2]
    assert body["code"] == "123456" and body["scopes"] == ["read", "update"]


def test_pair_rejects_bad_code_and_reports_reason(qnap):
    with pytest.raises(qnap_machine.PeerError):
        qnap_machine.pair(qnap.url, "12ab56")
    qnap.code["pair"] = 403
    with pytest.raises(qnap_machine.PeerError) as e:
        _pair(qnap)
    assert "期限切れ" in e.value.message and not qnap_machine.paired()


def test_sync_pulls_load_as_a_diff_and_feeds_the_existing_summary(qnap):
    _pair(qnap)
    r = qnap_machine.sync_once()
    assert r["ok"] and r["steps"]["load"]["applied"] == 5
    assert qnap_machine.load_store().count() == 5
    qnap.calls.clear()
    r = qnap_machine.sync_once()
    assert r["steps"]["load"]["applied"] == 0      # 2 回目は新しい点だけ（無ければ 0）
    assert [c for c in qnap.calls if c[1] == "/api/remote/load"][0][2]["since"] == [str(qnap.samples[-1]["t"])]
    qnap.samples.append(_sample(1_800_000_000 + 60 * 5))
    assert qnap_machine.sync_once()["steps"]["load"]["applied"] == 1
    assert qnap_machine.load_store().count() == 6      # 重複しない
    # 診断の「相手の負荷」と同じ要約・書き出しにそのまま出る（QNAP 固有の extra も残る）
    s = loadlog.summarize(qnap_machine.load_store(), hours=24 * 365 * 10, now=1_800_001_000)
    assert s["info"]["samples"] == 6 and s["daily"][0]["cpu_max"] == 2.5
    rows = loadlog.export(qnap_machine.load_store(), now=1_800_001_000)["samples"]
    assert rows[0]["extra"]["llama"]["gen_tps"] == 5.2 and rows[0]["extra"]["temp_c"] == 52.0


def test_sync_pages_with_has_more(qnap, monkeypatch):
    _pair(qnap)
    monkeypatch.setattr(qnap_machine, "PAGE", 2)
    assert qnap_machine.sync_once()["steps"]["load"]["applied"] == 5


def test_export_snapshot_is_written_only_when_changed(qnap):
    _pair(qnap)
    qnap_machine.sync_once()
    p = qnap_machine._dir() / "export.json"  # noqa: SLF001
    first = p.stat().st_mtime_ns
    qnap.export["exported_at"] = 2      # 時刻と記録の状態だけが変わった: 書き直さない
    qnap.export["load_recorder"] = {"pending_samples": 9}
    assert qnap_machine.sync_once()["steps"]["export"]["changed"] is False
    assert p.stat().st_mtime_ns == first
    qnap.export["models"] = []
    assert qnap_machine.sync_once()["steps"]["export"]["changed"] is True
    assert json.loads(p.read_text())["models"] == []


def test_sync_failure_is_visible_not_swallowed(qnap):
    _pair(qnap)
    qnap.code["load"] = 500
    r = qnap_machine.sync_once()
    assert r["ok"] is False and "500" in r["steps"]["load"]["error"]
    st = qnap_machine.public_status()
    assert "load" in st["last_error"] and any(not h["ok"] for h in st["history"])
    assert r["steps"]["export"]["ok"]      # 1 つの段の失敗で他の段は止まらない


def test_token_revoked_on_qnap_shows_401_reason(qnap, monkeypatch):
    _pair(qnap)
    secretbox.set_secret("qnap_token", "qa_" + "B" * 43)
    r = qnap_machine.sync_once()
    assert not r["ok"] and "401" in r["steps"]["load"]["error"]


def test_update_requires_confirm_in_api_and_uses_fixed_route(qnap, client):
    _pair(qnap)
    assert client.post("/api/v1/qnap/update", json={}, headers=CSRF_HEADERS).status_code == 400      # confirm が無い
    assert not [c for c in qnap.calls if c[1] == "/api/remote/update" and c[0] == "POST"]
    r = client.post("/api/v1/qnap/update", json={"confirm": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["target_version"] == "0.7.0"
    c = [c for c in qnap.calls if c[0] == "POST" and c[1] == "/api/remote/update"][0]
    assert c[3].get("X-Qnap-Update-Confirm") == "install" and c[3].get("Authorization") == f"Bearer {TOKEN}"
    for bad in ("../x", "http://evil/x", "1.2"):
        assert client.post("/api/v1/qnap/update", json={"confirm": True, "version": bad}, headers=CSRF_HEADERS).status_code == 422
    assert client.post("/api/v1/qnap/update", json={"confirm": True, "version": "0.5.14"}, headers=CSRF_HEADERS).json()["target_version"] == "0.5.14"
    qnap.update_status = 409
    assert client.post("/api/v1/qnap/update", json={"confirm": True}, headers=CSRF_HEADERS).status_code == 409      # 更新中は QNAP の理由が返る


def test_update_check_and_progress_are_reads(qnap, client):
    _pair(qnap)
    info = client.get("/api/v1/qnap/update", headers=CSRF_HEADERS).json()
    assert info["available"] and info["latest_version"] == "0.7.0" and info["previous_version"] == "0.5.14"
    assert not [c for c in qnap.calls if c[0] == "POST" and c[1] == "/api/remote/update"]


def test_endpoints_need_admin(qnap, anon_client):
    client = anon_client
    for method, path in (("GET", "/qnap"), ("POST", "/qnap/sync"), ("GET", "/qnap/load"), ("POST", "/qnap/update"), ("GET", "/qnap/data"), ("DELETE", "/qnap")):
        r = client.request(method, "/api/v1" + path, json={"confirm": True} if method == "POST" else None, headers={"X-Requested-With": "NewsHub"})
        assert r.status_code in (401, 403), (method, path, r.status_code)


def test_unpair_removes_token_and_copies(qnap):
    _pair(qnap)
    qnap_machine.sync_once()
    st = qnap_machine.unpair()
    assert not st["paired"] and not secretbox.has_secret("qnap_token")
    assert qnap_machine.load_store().count() == 0 and not (qnap_machine._dir() / "export.json").exists()  # noqa: SLF001


def test_diagnostics_shows_qnap_failure(qnap, client):
    _pair(qnap)
    qnap.code["load"] = 500
    qnap_machine.sync_once()
    d = client.get("/api/v1/diagnostics").json()
    assert d["qnap"]["paired"] and d["qnap"]["last_error"]
    assert any(p["area"] == "qnap" for p in d["problems"]), d.get("problems")


def test_qnap_side_disabled_is_explained(qnap, client):
    """QNAP 側のスイッチが無効のときは、403 の一般的な文ではなく「QNAP 側で遠隔の操作が無効です」と出す（LAN の外・権限不足と区別）。"""
    _pair(qnap)
    qnap.disabled = True
    r = qnap_machine.sync_once()
    assert not r["ok"] and "無効" in r["steps"]["load"]["error"]
    assert "無効" in qnap_machine.public_status()["last_error"]
    resp = client.get("/api/v1/qnap/update", headers=CSRF_HEADERS)
    assert resp.status_code == 403 and "無効" in resp.json()["detail"]
    resp = client.post("/api/v1/qnap/update", json={"confirm": True}, headers=CSRF_HEADERS)
    assert resp.status_code == 403 and "無効" in resp.json()["detail"]
    with pytest.raises(qnap_machine.PeerError) as e:
        qnap_machine.pair(qnap.url, "123456")
    assert "無効" in e.value.message
