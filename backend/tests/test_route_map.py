"""ルートマップ・機能マップ・関所の検査（route_map.py・route_verify.py・feature_map.py）と、関所へ寄せた道（egress.lan_client・proc.py・llm.trial_complete）の試験。

目的: (1) 地図がコードの実際と合っている（owner・LLM の用途・守りの主張・認証の無い API・外への出口・LLM の入口・subprocess）。
(2) 関所を通らない道を、足した時点で落とす（素の httpx・llm._post の直呼び・subprocess・認証の無い API。仮のコード木で確かめる）。
(3) 直ったのに KNOWN_GAPS に残る・古い分類が残る・生成物（docs/ROUTE-MAP.md・FEATURE-MAP.md）が古い、も落とす。
(4) 寄せた道が関所の約束を守る: LAN のゲートウェイ（私的は通すがメタデータは通さない）・許した命令だけの subprocess・評価の LLM の入口（金庫の検査・上限・台帳に書かない）。
根拠: 2026-11-30 利用者「QnapAssistant の統合の段 1: ルートマップ・機能マップ・関所の検査を入れ、関所を通っていない道を直す」。ControlDeck の test_route_map と同じ作り。外への通信は全部模擬。
"""
from __future__ import annotations

import asyncio
import textwrap
from pathlib import Path

import pytest

from noesis import egress, feature_map as fm, llm, proc, route_map, route_verify as rv


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------ 実際のコード木

def test_the_route_map_data_is_well_formed():
    # 目的: id の重複・不明な channel・stage・guards・ノードが無い、を持ち込まない
    assert route_map.validate() == []


def test_the_real_code_passes_every_check():
    # 目的: 新しい不合格が 0（関所を通らない道・地図に無い LLM の呼び出し・認証の無い API・地図の外の出口が無い）。足したら地図か KNOWN_GAPS に理由つきで書く
    bad = rv.failures(rv.verify())
    assert [f"{f.check} {f.target}: {f.detail}" for f in bad] == [], "./hub.sh route-verify で確かめ、route_map.py か route_verify.KNOWN_GAPS を直してください"


def test_generated_docs_match_the_code():
    # 目的: docs/ROUTE-MAP.md・FEATURE-MAP.md は生成物。コードと食い違ったら作り直させる（./hub.sh route-map・feature-map）
    assert route_map.DOC.read_text(encoding="utf-8") == route_map.render(), "docs/ROUTE-MAP.md が古い。./hub.sh route-map で作り直す"
    assert fm.DOC.read_text(encoding="utf-8") == fm.render(), "docs/FEATURE-MAP.md が古い。./hub.sh feature-map で作り直す"


def test_every_llm_purpose_is_on_the_map():
    # 目的: llm.PURPOSES と地図の purposes が双方向で一致（用途を足したら地図へ）
    mapped = {p for r in route_map.ROUTES for p in r.purposes}
    assert mapped == set(llm.PURPOSES)


def test_only_the_intended_routes_are_public():
    # 目的: 認証の依存が無い API は、意図した 6 本（health・auth の 3 つ・つなぐ番号・画面の配信）だけ
    rows = rv.collect_api()
    open_routes = {f"{r['method']} {r['path']}" for r in rows if not (rv.AUTH_DEPS & set(r["deps"]))}
    assert open_routes - {"GET /{path:path}"} == set(rv.PUBLIC_ROUTES) - {"GET /{path:path}"}


def test_work_in_progress_routes_skip_owner_and_guard_checks():
    # 目的: 作成中（wip）のルートは、owner のファイルがまだ無くても・守りが未実装でも検査を落とさない。マージしたら active にして検査を通す（ControlDeck の peer-link の例）
    wip = route(id="later", channel="egress", guards=("lan_only",), owner=("backend/noesis/not_yet.py",), status="wip")
    findings = rv.check_owners([wip], route_map.REPO) + rv.check_guards([wip], route_map.REPO)
    assert all(f.ok for f in findings) and [f.check for f in findings] == ["wip_route"]
    assert [r.id for r in route_map.ROUTES if r.status == "wip"] == []      # いまは作成中の道は無い（peer-link は #79 で active）


def test_calls_on_the_map_are_real_routes():
    # 目的: 地図の「この道で呼ばれる API」は登録された経路だけ（消した API が地図に残ると落ちる）
    # 根拠: 12/25 の整理で 6 本の経路を消した。link-read の一覧は ControlDeck が読みに来る道の正本
    api = [{"method": "GET", "path": "/api/v1/changes", "file": "x", "deps": set()}]
    got = rv.check_calls([route(calls=("GET /changes", "GET /atlas/suggest"))], api)
    assert [(f.target, f.ok) for f in got] == [("r GET /changes", True), ("r GET /atlas/suggest", False)]
    assert [r.id for r in route_map.ROUTES if r.calls] == ["link-read"]


def test_background_loops_match_what_main_starts(tmp_path):
    # 目的: main.py が起こすのに表（route_map.LOOPS）に無い仕事・表にあるのに起こしていない仕事・関数が無い仕事を落とす
    # 根拠: 背景の仕事は API でも出口でもないので、他の検査に掛からず地図から漏れる
    tree = make_tree(tmp_path, {
        "main.py": """
            import asyncio
            from noesis import work

            async def lifespan():
                tasks = [asyncio.create_task(work.loop()), asyncio.create_task(work.hidden())]
        """,
        "work.py": "async def loop():\n    pass\n\nasync def hidden():\n    pass\n\nasync def idle():\n    pass\n",
    })
    loops = [route_map.Loop(f, "main.py", "1 分", "ops", "-", "-", "-") for f in ("work.loop", "work.idle", "work.gone")]
    got = {(f.target, f.check): f.ok for f in rv.check_loops(tree, loops)}
    assert got == {("work.loop", "loop"): True, ("work.idle", "loop"): False, ("work.gone", "loop"): False, ("work.hidden", "loop_on_map"): False}


def test_peer_link_goes_through_the_sync_lan_gate():
    # 目的: Noesis 同士のデータリンク（peer.py）の外向きの通信は egress.lan_sync_client の関所を通り、素の httpx を呼ばない。メタデータのアドレスは断る
    import pytest as _pytest

    from noesis import peer

    assert not [f for f in rv.check_egress(route_map.ROUTES, route_map.REPO) if not f.ok]
    with _pytest.raises(egress.EgressRejected):
        egress.resolve_public_sync("169.254.169.254", 80, egress.PRIVATE_OK_POLICY)
    assert egress.resolve_public_sync("127.0.0.1", 18080, egress.PRIVATE_OK_POLICY) == ["127.0.0.1"]
    assert peer._Client("http://127.0.0.1:1", "t")._http.follow_redirects is False  # noqa: SLF001


# ------------------------------------------------------------ 仮のコード木で「落とす」ことを確かめる

def make_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / "backend" / "noesis" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return tmp_path


def route(**kw):
    base = dict(id="r", src="user", dst="backend", channel="api", carries="x", guards=(), owner=(), stage="screen")
    base.update(kw)
    return route_map.Route(**base)


def test_raw_httpx_outside_egress_fails(tmp_path):
    # 目的: 素の httpx.AsyncClient・urlopen を egress.py の外で呼ぶと落とす（調査の候補: _post_gateway・get_gateway_models・cli の urlopen）
    root = make_tree(tmp_path, {"a.py": "import httpx\nasync def f():\n    async with httpx.AsyncClient() as c:\n        await c.get('http://x')\n",
                                "b.py": "import urllib.request\ndef g():\n    return urllib.request.urlopen('http://x')\n"})
    got = {(f.target, f.check) for f in rv.check_egress([], root) if not f.ok}
    assert got == {("backend/noesis/a.py", "egress_raw_call"), ("backend/noesis/b.py", "egress_raw_call")}


def test_guard_user_must_be_an_egress_owner_on_the_map(tmp_path):
    # 目的: 関所（guarded_client・lan_client）を使うファイルは、地図の egress ルートの owner（地図に載っていない出口を作らない）
    root = make_tree(tmp_path, {"a.py": "from noesis import egress\ndef f():\n    return egress.guarded_client()\n"})
    assert [f.check for f in rv.check_egress([], root) if not f.ok] == ["guard_user_is_egress_owner"]
    ok = route(channel="egress", guards=("ssrf_guard",), owner=("backend/noesis/a.py",))
    assert [f for f in rv.check_egress([ok], root) if not f.ok] == []


def test_private_llm_calls_and_foreign_endpoints_fail(tmp_path):
    # 目的: llm._post・_post_gateway の直呼び（予算・金庫の検査を通らない）と、llm.py の外の chat completions の宛先を落とす（調査の候補: llm_try・numeric_try）
    root = make_tree(tmp_path, {"t.py": "from noesis import llm\nasync def f():\n    return await llm._post_gateway('u', {}, 'k', 1)\n",
                                "u.py": "URL = 'http://h/v1/chat/completions'\n"})
    got = {(f.target, f.check) for f in rv.check_llm([], root) if not f.ok}
    assert got == {("backend/noesis/t.py", "llm_private_call"), ("backend/noesis/u.py", "llm_endpoint_outside_llm")}


def test_llm_callers_must_be_on_the_map(tmp_path):
    # 目的: llm.complete を呼ぶファイルが地図の llm ルートの owner に無いと落とす（新しい LLM の呼び出しは先に地図へ）
    root = make_tree(tmp_path, {"c.py": "from noesis import llm\nasync def f():\n    return await llm.complete('m', [])\n"})
    assert [f.check for f in rv.check_llm([], root) if not f.ok] == ["llm_caller_on_map"]
    owner = route(channel="llm", owner=("backend/noesis/c.py",))
    assert [f for f in rv.check_llm([owner], root) if not f.ok] == []


def test_subprocess_only_in_proc_and_never_shell(tmp_path):
    # 目的: subprocess・os.system は proc.py だけ。shell=True はどこでも落とす（調査の候補: updater の subprocess）
    root = make_tree(tmp_path, {"s.py": "import subprocess\ndef f():\n    subprocess.run(['ls'])\n",
                                "o.py": "import os\ndef g():\n    os.system('ls')\n",
                                "h.py": "def h(run):\n    run('ls', shell=True)\n"})
    got = {(f.target, f.check) for f in rv.check_subprocess([], root) if not f.ok}
    assert ("backend/noesis/s.py", "subprocess_outside_proc") in got and ("backend/noesis/o.py", "subprocess_outside_proc") in got
    assert ("backend/noesis/h.py", "subprocess_shell_true") in got


def test_api_without_auth_fails_unless_listed_public():
    # 目的: 認証の依存が無い API は PUBLIC_ROUTES に理由つきで載せない限り落とす。載せたのにもう無いものも落とす
    rows = [{"method": "GET", "path": "/api/v1/open", "file": "backend/noesis/x.py", "deps": set()},
            {"method": "GET", "path": "/api/v1/ok", "file": "backend/noesis/x.py", "deps": {"require_admin"}}]
    checks = {(f.target, f.check) for f in rv.check_api([], rows, {}) if not f.ok}
    assert ("GET /api/v1/open", "api_auth") in checks and ("GET /api/v1/ok", "api_auth") not in checks
    assert not [f for f in rv.check_api([], rows[:1], {"GET /api/v1/open": "理由"}) if not f.ok and f.check == "api_auth"]
    assert ("GET /api/v1/gone", "api_public_stale") in {(f.target, f.check) for f in rv.check_api([], [], {"GET /api/v1/gone": "理由"}) if not f.ok}


def test_known_gap_that_no_longer_applies_fails():
    # 目的: 直ったのに KNOWN_GAPS に残っているものは不合格（黙って許さない）。既知のうちは新しい不合格に数えない
    gap = rv.Gap("理由", "課題", "低")
    stale = rv.failures(rv.verify(known={("nowhere", "egress_raw_call"): gap}))
    assert [(f.target, f.check) for f in stale] == [("nowhere", "egress_raw_call")]
    findings = [rv.Finding("a", "c", False, "d")]
    assert rv.failures(rv._apply_known(findings, {("a", "c"): gap})) == []  # noqa: SLF001


def test_a_claimed_guard_without_implementation_fails(tmp_path):
    # 目的: 守りの主張（guards）の実装が owner に無ければ「主張が裏付けられない」で落とす
    root = make_tree(tmp_path, {"p.py": "def f():\n    return 1\n"})
    bad = [f for f in rv.check_guards([route(guards=("signature",), owner=("backend/noesis/p.py",))], root) if not f.ok]
    assert [f.check for f in bad] == ["guard:signature"]


# ------------------------------------------------------------ 機能マップ

def test_feature_map_has_no_unassigned_or_conflicting_items():
    # 目的: どの API・画面・ファイルも、ちょうど 1 つの機能に属する。2 つの機能が同じパスを持たない・古い分類が残らない
    bad = fm.failures(fm.build())
    assert [f"{p['check']} {p['target']}: {p['detail']}" for p in bad] == [], "feature_map.py の FEATURES に足して ./hub.sh feature-map で作り直してください"


def test_more_specific_pattern_wins_and_equal_ones_conflict(monkeypatch):
    # 目的: ファイルの持ち主は「最も具体的な指定」。同じ具体さの 2 機能は衝突として検知する
    a = fm.Feature("a", "A", "read", "", code=("backend/x/**",))
    b = fm.Feature("b", "B", "read", "", code=("backend/x/y_*.py",))
    c = fm.Feature("c", "C", "read", "", code=("backend/x/y_*.py",))
    monkeypatch.setattr(fm, "FEATURES", (a, b))
    assert [f.id for f in fm.owners("backend/x/y_1.py")] == ["b"] and [f.id for f in fm.owners("backend/x/z.py")] == ["a"]
    monkeypatch.setattr(fm, "FEATURES", (a, b, c))
    assert {f.id for f in fm.owners("backend/x/y_1.py")} == {"b", "c"}


def test_unassigned_and_duplicate_api_are_reported():
    # 目的: 属さない API・2 回登録された経路を検知する
    rows = [{"method": "GET", "path": "/zzz-unknown/a", "file": "x.py", "count": 1}, {"method": "GET", "path": "/news/items", "file": "x.py", "count": 2}]
    checks = {(p["check"], p["target"]) for p in fm.build(api=rows)["problems"]}
    assert ("api_unassigned", "GET /zzz-unknown/a") in checks and ("api_duplicate", "GET /news/items") in checks


def test_stale_known_gap_and_stale_patterns_fail(monkeypatch):
    # 目的: 直ったのに残った既知の例外・何にも当たらない分類の指定は不合格
    monkeypatch.setattr(fm, "KNOWN_GAPS", {("x", "api_unassigned"): fm.Gap("理由", "課題")})
    assert ("api_unassigned", "x") in {(p["check"], p["target"]) for p in fm.failures(fm.build())}
    ghost = fm.Feature("ghost", "G", "read", "", api=("/no-such",), code=("backend/no_such/**",), docs=("no-such.md",))
    monkeypatch.setattr(fm, "KNOWN_GAPS", {})
    monkeypatch.setattr(fm, "FEATURES", fm.FEATURES + (ghost,))
    assert {"stale_api", "stale_code", "stale_docs"} <= {p["check"] for p in fm.failures(fm.build())}


def test_screens_come_from_the_route_table():
    # 目的: 画面は App.tsx の route 表から作る（手で並べない）。行き先・選ぶ並びの名前（layouts/nav.tsx。段 1 で AppLayout の NAV から移した）を添える
    screens = {s["path"]: s for s in fm.collect_screens()}
    assert screens["/diagnostics"]["file"].endswith("pages/Diagnostics.tsx") and screens["/"]["label"] == "今週" and screens["/entities"]["label"] == "物"
    assert "/entities/:id" in screens


# ------------------------------------------------------------ API

def test_map_apis_require_admin_and_match_the_data(admin_client, anon_client=None):
    # 目的: ルートマップ・機能マップの API は管理者だけ。応答は地図のデータと検査の結果（新しい不合格 0）を返す
    from fastapi.testclient import TestClient

    from noesis.main import app

    with TestClient(app) as anon:
        assert anon.get("/api/v1/route-map").status_code == 401 and anon.get("/api/v1/feature-map").status_code == 401
    data = admin_client.get("/api/v1/route-map").json()
    assert [r["id"] for r in data["routes"]] == [r.id for r in route_map.ROUTES] and data["verify"]["failed"] == []
    assert data["verify"]["total"] > 100
    feats = admin_client.get("/api/v1/feature-map").json()
    assert [f["id"] for f in feats["features"]] == [f.id for f in fm.FEATURES] and [p for p in feats["problems"] if not p["known"]] == []


# ------------------------------------------------------------ 寄せた道の約束

def test_lan_policy_allows_private_but_never_metadata():
    # 目的: ゲートウェイ（LAN）の出口は、私的・ループバックを通すが、クラウドのメタデータ（リンクローカル）・マルチキャストは通さない。既定の方針は私的を通さないまま
    policy = egress.PRIVATE_OK_POLICY
    assert run(egress.resolve_public("192.168.1.20", 8080, policy)) == ["192.168.1.20"]
    assert run(egress.resolve_public("127.0.0.1", 9000, policy)) == ["127.0.0.1"]
    for bad in ("169.254.169.254", "224.0.0.1", "0.0.0.0"):
        with pytest.raises(egress.EgressRejected):
            run(egress.resolve_public(bad, 80, policy))
    with pytest.raises(egress.EgressRejected):
        run(egress.resolve_public("192.168.1.20", 80))      # 既定の方針は私的を通さない
    with pytest.raises(egress.EgressRejected):
        run(egress.resolve_public("93.184.216.34", 8080))   # 既定の方針は 80・443 以外のポートも通さない


def test_gateway_calls_go_through_the_lan_gate(monkeypatch):
    # 目的: _post_gateway・get_gateway_models が egress.lan_client を通る（素の httpx を使わない）。メタデータの URL は LlmUnavailable で断る
    import httpx

    seen = []
    real = egress.lan_client

    def spy(**kw):
        seen.append(kw)
        return real(**kw)
    monkeypatch.setattr(egress, "lan_client", spy)
    with pytest.raises(llm.LlmUnavailable):
        run(llm._post_gateway("http://169.254.169.254/v1", {"messages": []}, "", 2))  # noqa: SLF001
    with pytest.raises(llm.LlmUnavailable):
        run(llm.get_gateway_models("http://169.254.169.254/v1", ""))
    assert len(seen) == 2 and isinstance(seen[0]["timeout"], httpx.Timeout)


def test_local_status_refuses_public_hosts():
    # 目的: CLI のハブの生き死にの確認（egress.local_status）は、ループバック・私的なアドレス以外へ行かない
    for url in ("http://example.com/", "http://93.184.216.34/", "https://127.0.0.1/"):
        with pytest.raises(egress.EgressRejected):
            egress.local_status(url)


def test_proc_refuses_commands_that_are_not_allowed(tmp_path):
    # 目的: subprocess の入口は許した命令（インストーラーの台本）だけを起こす。別の命令は起こさず断る
    for cmd in (["ls"], ["/bin/sh", "-c", "echo hi"], ["/bin/sh", "-c"]):
        with pytest.raises(proc.CommandRefused):
            proc.spawn_detached(cmd, {}, tmp_path)


def test_trial_complete_uses_the_vault_check_cap_and_ledger_free_path(monkeypatch):
    # 目的: 評価の入口は、金庫の印のある本文を断る・プロセスの上限を持つ・400 以上は状態つきで投げる・台帳に数えない
    from noesis.knowledge import guard

    calls = []

    async def post(base, body, key, timeout):
        calls.append((base, body.get("model")))
        return 200, '{"choices":[{"message":{"content":"ok"}}]}'
    monkeypatch.setattr(llm, "_post_gateway", post)
    msgs = [{"role": "user", "content": "hi"}]
    raw = run(llm.trial_complete("gateway", "m", msgs, key="k", base_url="http://h/v1"))
    assert llm.reply_text("gateway", "m", raw) == "ok" and calls == [("http://h/v1", "m")]
    assert llm.calls_today() == 0      # 台帳に数えない
    with pytest.raises(llm.LlmNotAllowed):
        run(llm.trial_complete("gateway", "m", [{"role": "user", "content": guard.VaultText("秘")}], key="k", base_url="http://h/v1"))

    async def refuse(base, body, key, timeout):
        return 422, '{"error":{"message":"no schema"}}'
    monkeypatch.setattr(llm, "_post_gateway", refuse)
    with pytest.raises(llm.LlmHttpError) as err:
        run(llm.trial_complete("gateway", "m", msgs, key="k", base_url="http://h/v1"))
    assert err.value.status == 422
    monkeypatch.setattr(llm, "_trial_calls", [llm.TRIAL_MAX_CALLS])
    with pytest.raises(llm.LlmQuotaLimit):
        run(llm.trial_complete("gateway", "m", msgs, key="k", base_url="http://h/v1"))
