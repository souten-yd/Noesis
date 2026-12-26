"""試験の共通の準備。外へ通信しない・本物のデータの置き場を使わない。

- 試験ごとに NOESIS_DATA を一時のフォルダへ（記事の DB・設定・認証・秘密がすべてそこ）。ユーザーの置き場（~/.local/share/noesis）には触れない。
- 取得の見張り（定期取得）は動かさない（NOESIS_AUTO=0。外へ通信するため）。
"""
from __future__ import annotations

import os
import tempfile

_boot = tempfile.mkdtemp(prefix="noesis-test-boot-")
os.environ["NOESIS_DATA"] = _boot
os.environ["NOESIS_AUTO"] = "0"
for _name in ("NOESIS_HOST", "NOESIS_PORT"):
    os.environ.pop(_name, None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

CSRF_HEADERS = {"X-Requested-With": "Noesis"}
ADMIN_NAME = "admin"
ADMIN_PASSWORD = "-".join(["test", "password", "1234"])      # 見本の値は実行時に組み立てる（AGENTS.md 1）
USER_PASSWORD = "-".join(["news", "test", "password"])


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOESIS_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("NOESIS_AUTO", "0")
    from noesis import auth, autoupdate, llm, service

    monkeypatch.setattr(autoupdate, "repo_root", lambda: tmp_path / "no-checkout")      # 「更新する」の試験が、本物の checkout を切り替えないように

    auth._failures.clear()  # noqa: SLF001
    llm.reset_minute_window()
    from noesis import llm_models

    llm.MODEL_STATS.clear()
    llm._model_day[0] = llm._today()  # noqa: SLF001
    llm_models.reset()
    service._status.clear()
    service._last.update(started=0.0, finished=None, new=0)
    from noesis import metrics, rest, store, writer

    store.forget_seen()
    from noesis.knowledge import guard

    guard.clear()      # 「金庫を読んだ」印（この処理の中だけの印）を次の試験へ残さない。残ると、並びしだいで後の試験の LLM の呼び出しが断られる
    rest.invalidate()
    metrics.reset()
    from noesis import politeness

    async def _no_wait(seconds):      # ホストごとの間隔（politeness）は試験では待たない
        return None

    politeness.reset()
    monkeypatch.setattr(politeness, "_sleep", _no_wait)
    yield
    writer.forget_all()      # 書き手のスレッドを止める（バッファの未保存分は試験ごとに捨てる）
    from noesis import db

    db.forget_engines()      # DB の接続を閉じる（fd を試験の数だけ残さない）
    auth.forget_connections()


@pytest.fixture()
def anon_client(isolated_data):
    from noesis.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture()
def client(anon_client):
    """管理者を作ってログイン済みの client。"""
    r = anon_client.post("/api/v1/auth/setup", json={"username": ADMIN_NAME, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return anon_client


@pytest.fixture()
def admin_client(client):
    return client


def user_id(name: str = "admin") -> int:
    """利用者の id（なければ作る）。記事の操作・好みの試験が、利用者ごとの分けを確かめるのに使う。"""
    from noesis import auth

    row = auth._db().execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()  # noqa: SLF001
    return row[0] if row else auth.create_user(name, USER_PASSWORD)


def login(client, name: str = "admin", role: str = ""):
    """その利用者でログインし直した client を返す（cookie を入れ替える）。"""
    user_id(name)
    client.cookies.clear()
    r = client.post("/api/v1/auth/login", json={"username": name, "password": ADMIN_PASSWORD if name == ADMIN_NAME else USER_PASSWORD})
    assert r.status_code == 200, r.text
    return client


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    """fixture の準備が途中で失敗しても、その間に起こした 2 台構成の子（noesis.cli run）を残さない（yield の後の片付けは、準備が失敗すると走らない）。"""
    from tests import peer_nodes

    before = len(peer_nodes.ALL_NODES)
    outcome = yield
    if outcome.excinfo is not None:
        peer_nodes.reap_nodes(before)
