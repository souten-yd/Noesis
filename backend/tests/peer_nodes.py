"""2 つの Noesis を、同じ機械の別のポート・別の置き場で起こす道具（試験の共通部品。`test_peer_link.py`・`test_peer_cost.py` が使う）。

本物の通信で確かめるため、各 Noesis は別のプロセス（python -m noesis.cli run）。外へ通信しない（NOESIS_AUTO=0。負荷の計測・同期の見張りだけ NOESIS_PEER_LOOPS=1 で動かす）。
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
ADMIN = "admin"
PASSWORD = "-".join(["peer", "test", "password", "1234"])
CSRF = {"X-Requested-With": "Noesis"}


ALL_NODES: list["Node"] = []      # 起こした Node の全部。pytest が落ちる・fixture の準備が途中で失敗するときも、子を残さないための名簿


def _pdeathsig() -> None:
    """親（pytest）が SIGKILL・タイムアウトで死んでも、子の noesis.cli run が残らないように、親の死で SIGKILL を受ける（Linux）。"""
    try:
        import ctypes

        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)      # PR_SET_PDEATHSIG
    except Exception:
        pass


def kill_group(proc: subprocess.Popen | None, grace: float = 15.0) -> None:
    """子とその子孫（プロセスグループ）を止める。terminate → 待つ → kill。すでに終わっていても安全。"""
    if proc is None:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, OSError):
        pgid = None
    if proc.poll() is None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pgid, sig) if pgid else proc.send_signal(sig)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            try:
                proc.wait(timeout=grace if sig == signal.SIGTERM else 10)
                break
            except subprocess.TimeoutExpired:
                continue
    if pgid:      # 親が先に終わっても、同じグループの孫が残っていれば落とす
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def reap_nodes(since: int = 0) -> None:
    for n in ALL_NODES[since:]:
        n.cleanup()


atexit.register(reap_nodes)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Node:
    def __init__(self, name: str, *, loops: bool = False, load_interval: str = "0.3", settings: dict | None = None) -> None:
        self.name = name
        self.dir = Path(tempfile.mkdtemp(prefix=f"noesis-{name}-"))
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.env = {**os.environ, "NOESIS_DATA": str(self.dir / "data"), "NOESIS_AUTO": "0", "NOESIS_HOST": "127.0.0.1", "NOESIS_PORT": str(self.port),
                    "NOESIS_LOAD_INTERVAL": load_interval, "NOESIS_PEER_LOOPS": "1" if loops else "0", "PYTHONPATH": str(BACKEND)}
        for k in ("CONTROL_DECK_CONFIG", "NOESIS_SETUP_TOKEN"):
            self.env.pop(k, None)
        self.proc: subprocess.Popen | None = None
        self.procs: list[subprocess.Popen] = []      # 起こした子の全部（proc を差し替えても、残さず止められる）
        ALL_NODES.append(self)
        self.http = httpx.Client(base_url=self.url, timeout=30, headers=CSRF)
        if settings is not None:
            self.put_settings_file(settings)

    @property
    def data(self) -> Path:
        return self.dir / "data"

    def put_settings_file(self, cfg: dict) -> None:
        (self.data / "news").mkdir(parents=True, exist_ok=True)
        (self.data / "news" / "settings.json").write_text(json.dumps(cfg), encoding="utf-8")

    def run_py(self, code: str) -> str:
        """同じ置き場に対して小さな python を流す（見本のデータを入れる・中を覗く）。起きているサーバーとは別のプロセス。"""
        r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=self.env, cwd=BACKEND, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr[-2000:]
        return r.stdout

    def start(self) -> None:
        log = open(self.dir / "server.log", "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "noesis.cli", "run"], env=self.env, cwd=BACKEND, stdout=log, stderr=log,
                                     start_new_session=True, preexec_fn=_pdeathsig)
        self.procs.append(self.proc)
        for _ in range(120):
            try:
                if self.http.get("/api/v1/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                break
            time.sleep(0.25)
        tail = (self.dir / 'server.log').read_text(errors="replace")[-1500:]
        self.stop()      # 起きなかった子（応答しないまま生きている）を残さない
        raise RuntimeError(f"{self.name} が起きませんでした: {tail}")

    def stop(self) -> None:
        for p in {id(x): x for x in [*self.procs, self.proc] if x is not None}.values():
            kill_group(p)
        self.http.close()

    def login_admin(self) -> None:
        r = self.http.post("/api/v1/auth/setup", json={"username": ADMIN, "password": PASSWORD})
        assert r.status_code == 200, r.text

    def api(self, method: str, path: str, **kw) -> httpx.Response:
        return self.http.request(method, f"/api/v1{path}", **kw)

    def log_tail(self, n: int = 4000) -> str:
        for _ in range(20):      # 500 を返したあとに traceback が書かれる（応答が先）。少し待ってから読む
            try:
                if "Traceback" in (self.dir / "server.log").read_text(errors="replace"):
                    break
            except OSError:
                break
            time.sleep(0.25)
        try:
            return (self.dir / "server.log").read_text(errors="replace")[-n:]
        except OSError:
            return ""

    def must_ok(self, r: httpx.Response) -> httpx.Response:
        """失敗したら、サーバーのログ（落ちた回の traceback）を添えて落とす。500 の原因が試験の出力に残る。"""
        assert r.status_code < 400, f"{self.name}: {r.request.method} {r.request.url.path} -> {r.status_code} {r.text[:300]}\n--- {self.name} server.log ---\n{self.log_tail()}"
        return r

    def cleanup(self) -> None:
        import shutil

        self.stop()
        if os.environ.get("PEER_TEST_KEEP") != "1":      # 落ちたときの調べ用: PEER_TEST_KEEP=1 で置き場とログを残す
            shutil.rmtree(self.dir, ignore_errors=True)


SEED = """
from datetime import datetime, timedelta, timezone
from noesis import db as news_db, sources, store
from noesis.db import Entity, Relationship
now = datetime.now(timezone.utc)
with news_db.session() as db:
    store.upsert_items(db, [sources.make_item(kind="news", source="s", source_key="s", title=f"記事{i}", url=f"https://news.example.test/a/{i}", summary=f"要約{i}", image=None, published=now - timedelta(hours=i)) for i in range(%(n)d)])
    es = [Entity(key=f"thing{i}", name=f"物{i}", type="software") for i in range(4)]
    db.add_all(es)
    db.flush()
    db.add_all([Relationship(subject_id=es[0].id, object_id=es[1].id, type="uses", status="extracted", confidence=0.9),
                Relationship(subject_id=es[1].id, object_id=es[2].id, type="uses", status="extracted", confidence=0.8),
                Relationship(subject_id=es[2].id, object_id=es[3].id, type="uses", status="extracted", confidence=0.7, sensitivity="confidential")])
    db.commit()
from noesis import writer
writer.shutdown()
"""
