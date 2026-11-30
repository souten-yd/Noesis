"""目的: 分析用の取り出し（analysis.py・llm.analysis_complete/gateway_status/gateway_load）の試験。ゲートウェイは偽物に差し替える（外へ通信しない）。
  走る条件（loaded かつ空き／空いて久しければ載せ替え／前景が動いていれば走らない／status が使えなければ走らない）・2 記事ずつ 8 並列の同時数の上限・
  思考オフの本文と X-LLM-Priority: background の要求への混入・やり直し（合格しない記事だけ strict で 1 回）・前景が来たら新しい塊を送らず譲る・
  分析が入のとき下ごしらえと夜の取り出し直しが取り出しをしないこと・切のときは今までどおり・診断の数え。
根拠: 利用者 2026-11-30「分析用の取り出しの経路」。実測（~/ControlDeck-評価/ の Radiance の並列数と 1 回の記事数・関係の取り出しのモデル比較）で、
  取り出しだけ・思考オフ・1 回 2 記事・8 並列が最良（関係 P 28→66%・R 10→25%）。ControlDeck のチャット・開発（前景）を邪魔しないことが条件（status を見て譲る）。
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from sqlalchemy import select

from qnapnewshub import analysis, diagnostics, egress, llm, prep, settings, writer
from qnapnewshub import db as news_db
from qnapnewshub.db import NewsItem
from tests.test_news_llm_prep import chat, rows_of, run

GW_URL = "http://" + ".".join(["192", "168", "0", "10"]) + ":8765/api/v1/llm/v1"      # 見本の私的な IP（LAN）。試験の中だけ
GW_KEY = "gw-" + "k" * 12
MODEL = "qwen3.8-27b-radiance"


def configure(analysis_changes=None, gateway=True, **llm_changes):
    cfg = settings.load()
    cfg["llm"].update(llm_changes)
    if gateway:
        cfg["llm"]["gateway"] = {**cfg["llm"]["gateway"], "enabled": True, "base_url": GW_URL, "model": "auto"}
    cfg["llm"]["analysis"] = {**cfg["llm"]["analysis"], **(analysis_changes or {})}
    settings.save(cfg)


def extract_reply(messages, drop=()):
    count = len([ln for ln in messages[1]["content"].splitlines() if ln[:1].isdigit() and ". " in ln[:5]])
    return json.dumps({str(n): {"entities": [{"name": "Qwen 3.5", "type": "model"}], "facts": [], "relations": []} for n in range(1, count + 1) if n not in drop})


class FakeGateway:
    """ゲートウェイの偽物。status は書き換えられる。chat の同時数・要求の本文・載せた回数を記録する。"""

    def __init__(self, monkeypatch, *, active=0, loaded=(MODEL,), last_fg=None, status_code=200, reply=None, now=10_000.0):
        self.state = {"active_requests": active, "background_requests": 0, "last_foreground_at": last_fg, "loaded": list(loaded), "now": now}
        self.status_code = status_code
        self.reply = reply or (lambda body, n: extract_reply(body["messages"]))
        self.chats: list[dict] = []
        self.loads: list[str] = []
        self.status_calls = 0
        self.inflight = self.max_inflight = 0
        self.on_chat = None
        monkeypatch.setattr(llm, "_request_gateway", self.request)
        monkeypatch.setattr(llm, "_post_gateway", self.post)

    async def request(self, method, path, body, key, timeout, base_url):
        assert base_url == GW_URL and key == GW_KEY
        if method == "GET" and path == "/status":
            self.status_calls += 1
            return (self.status_code, json.dumps(self.state)) if self.status_code == 200 else (self.status_code, "{}")
        if method == "POST" and path.startswith("/models/") and path.endswith("/load"):
            name = path[len("/models/"):-len("/load")]
            self.loads.append(name)
            self.state["loaded"].append(name)
            return 200, json.dumps({"ready": True})
        raise AssertionError(f"想定外の要求 {method} {path}")

    async def post(self, base, body, key, timeout):
        assert base == GW_URL and key == GW_KEY
        self.chats.append(body)
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            await asyncio.sleep(0.01)      # 同時に飛んでいる本数を見られるよう、他の塊に順番を渡す
            if self.on_chat:
                self.on_chat(len(self.chats), self)
            return chat(self.reply(body, len(self.chats)))
        finally:
            self.inflight -= 1


@pytest.fixture(autouse=True)
def gw_key():
    llm.set_gateway_key(GW_KEY)
    analysis._gave_up.clear()
    analysis._running[0] = False
    analysis.LAST.clear()
    yield


def extracted_ids(ids):
    writer.flush("test")
    with news_db.session() as db:
        return {i for i in ids if db.get(NewsItem, i).extract_v}


# ---- 設定 ----

def test_settings_defaults_validation_and_roundtrip(admin_client):
    """目的: llm.analysis の既定は採用値（入・qwen3.8-27b-radiance・2 記事・8 並列・思考オフ・10 分・載せ替え可・1 回 2000 件）。範囲外・形の違いは断る。ゲートウェイの thinking の既定は真（モデルの既定のまま。Strata の Inkling は Qwen 用の思考オフの引数で動かない）。
    根拠: 実測の採用値。設定の画面（エキスパート）で変えられるが、壊れた値で保存できてはいけない。"""
    cfg = settings.load()["llm"]
    assert cfg["analysis"] == {"enabled": True, "model": "qwen3.8-27b-radiance", "batch": 2, "parallel": 8, "thinking": False, "idle_minutes": 10, "swap_when_idle": True, "max_per_run": 2000, "lead_chars": 7000}
    assert cfg["gateway"]["thinking"] is True
    for bad in ({"batch": 0}, {"batch": 11}, {"parallel": 0}, {"parallel": 33}, {"idle_minutes": 0}, {"max_per_run": 0}, {"model": "bad model!"}):
        assert admin_client.put("/api/v1/news/settings", json={"llm": {"analysis": bad}}).status_code == 422, bad
    ok = admin_client.put("/api/v1/news/settings", json={"llm": {"analysis": {"parallel": 4, "thinking": True}, "gateway": {"thinking": False}}})
    assert ok.status_code == 200 and ok.json()["settings"]["llm"]["analysis"]["parallel"] == 4 and ok.json()["settings"]["llm"]["gateway"]["thinking"] is False


# ---- 純粋な判定 ----

def test_decide_and_should_yield_tables():
    """目的: status の各状態での動き。loaded かつ空き→走る／空いて久しい→載せ替え／前景が最近・載せ替え不可・前景が動いている・status が無い→何もしない。譲る判定も同じ決まり。
    根拠: ControlDeck のチャット・開発を邪魔しない（利用者の条件）。使えないときは安全側。"""
    a = settings.load()["llm"]["analysis"]

    def st(active=0, loaded=(MODEL,), last=None, now=10_000.0):
        return {"active_requests": active, "loaded": list(loaded), "last_foreground_at": last, "now": now}

    assert analysis.decide(a, st()) == "run" and analysis.decide(a, st(last=10_000.0 - 601)) == "run"
    assert analysis.decide(a, st(last=9_999.0)) == "skip"      # 載っていても、前景が idle_minutes 以内に動いていたら走らない（OpenCode の手順の合間は処理中 0 になる）
    assert analysis.decide(a, st(active=1)) == "skip" and analysis.decide(a, None) == "skip"
    assert analysis.decide(a, st(loaded=[], last=10_000.0 - 601)) == "load" and analysis.decide(a, st(loaded=[], last=None)) == "load"
    assert analysis.decide(a, st(loaded=[], last=10_000.0 - 599)) == "skip"
    assert analysis.decide({**a, "swap_when_idle": False}, st(loaded=[], last=None)) == "skip"
    assert analysis.decide(a, st(loaded=["other"], active=1, last=0)) == "skip"
    assert analysis.should_yield(None, 1.0) and analysis.should_yield(st(active=1), 1.0)
    assert analysis.should_yield(st(last=10_001.0), 10_000.0) and not analysis.should_yield(st(last=9_999.0), 10_000.0) and not analysis.should_yield(st(last=None), 10_000.0)


# ---- 走る・走らない ----

def test_runs_extract_only_thinking_off_two_per_call(monkeypatch):
    """目的: loaded で空きなら、取り出しだけ（ja・img・topics を頼まない）・思考オフの本文・1 回 2 記事で流し、結果を Write Coordinator 経由で保存する（extract_v が付き、物ができる）。2 回目は済みの記事を選ばない。
    根拠: 実測の採用値。思考オフを足さないと思考が出力枠を使い切り、本文が空になる。"""
    configure()
    gw = FakeGateway(monkeypatch)
    ids, _ = rows_of(5)
    out = run(analysis.run())
    assert out["state"] == "done" and out["done"] == 5 and out["calls"] == 3 and out["failed"] == 0 and len(gw.chats) == 3 and gw.loads == []
    sizes = sorted(len([ln for ln in c["messages"][1]["content"].splitlines() if ln[:1].isdigit() and ". " in ln[:5]]) for c in gw.chats)
    assert sizes == [1, 2, 2]
    for body in gw.chats:
        assert body["model"] == MODEL and body["chat_template_kwargs"] == {"enable_thinking": False} and body["reasoning"] == {"enabled": False} and body["reasoning_effort"] == "none"
        text = body["messages"][1]["content"]
        assert '"entities"' in text and '"ja"' not in text and "- ja:" not in text and "- img:" not in text      # 取り出しだけ
    assert run(analysis.run())["state"] == "idle" and len(gw.chats) == 3      # まだ DB へ書く前でも、積んだ分は選び直さない
    assert extracted_ids(ids) == set(ids)
    assert llm.extra_today("analysis_done") == 5 and llm.extra_today("analysis_calls") == 3 and llm.extra_today("analysis_runs") == 1
    assert llm.stats()["total"] == 0      # OpenRouter の 1 日の台帳には数えない


def test_thinking_on_does_not_add_the_off_switches(monkeypatch):
    """目的: 設定で思考を入にしたら、思考を切る本文を足さない。根拠: 設定の thinking が効くこと。"""
    configure({"thinking": True})
    gw = FakeGateway(monkeypatch)
    rows_of(2)
    run(analysis.run())
    assert gw.chats and all("chat_template_kwargs" not in b and "reasoning_effort" not in b for b in gw.chats)


def test_concurrency_never_exceeds_parallel(monkeypatch):
    """目的: 2 記事ずつの塊を同時に流す本数が parallel（ここでは 3）を超えない。parallel 8 でも 8 を超えない。
    根拠: ゲートウェイの同時 1 本・1 分 6 回の上限の外で走るので、自分の parallel だけが歯止め。"""
    configure({"parallel": 3})
    gw = FakeGateway(monkeypatch)
    rows_of(24)
    run(analysis.run())
    assert len(gw.chats) == 12 and 1 < gw.max_inflight <= 3
    configure({"parallel": 8})
    gw2 = FakeGateway(monkeypatch)
    rows_of(40, tag="f")
    run(analysis.run())
    assert 3 < gw2.max_inflight <= 8


def test_status_unusable_or_busy_means_no_run(monkeypatch):
    """目的: status が 404 など使えない・active_requests>0 のときは、何も送らず見送る（次の回へ）。根拠: 安全側。前景（チャット・開発）を邪魔しない。"""
    configure()
    rows_of(4)
    gw = FakeGateway(monkeypatch, status_code=404)
    assert run(analysis.run())["state"] == "skipped" and gw.chats == [] and gw.loads == []
    gw = FakeGateway(monkeypatch, active=1)
    assert run(analysis.run())["state"] == "skipped" and gw.chats == []
    assert llm.extra_today("analysis_skip") == 2


def test_swaps_model_in_only_when_idle_long_enough(monkeypatch):
    """目的: モデルが載っていないとき、前景から idle_minutes 以上たっていれば load してから走る。最近まで前景があった・swap_when_idle が偽なら load せず見送る。
    根拠: 別のモデルが載っているところへ割り込んで載せ替えると、前景のモデルを追い出す。空いて久しいときだけ。"""
    configure()
    rows_of(2)
    gw = FakeGateway(monkeypatch, loaded=["other"], last_fg=10_000.0 - 60)
    assert run(analysis.run())["state"] == "skipped" and gw.loads == [] and gw.chats == []
    gw = FakeGateway(monkeypatch, loaded=["other"], last_fg=10_000.0 - 601)
    out = run(analysis.run())
    assert out["state"] == "done" and out["loaded"] and gw.loads == [MODEL] and len(gw.chats) == 1 and llm.extra_today("analysis_loaded") == 1
    configure({"swap_when_idle": False})
    analysis._gave_up.clear()
    rows_of(2, tag="g")
    gw = FakeGateway(monkeypatch, loaded=["other"], last_fg=None)
    assert run(analysis.run())["state"] == "skipped" and gw.loads == []


def test_yields_when_foreground_arrives(monkeypatch):
    """目的: 走っている間に前景が来たら（last_foreground_at が走り始めより新しい）、新しい塊を送るのをやめて終わる。送り済みの分は待つ。次の回では前景が収まっていれば続きから。
    根拠: 利用者「前景が来たら譲る」。"""
    configure({"parallel": 1})
    gw = FakeGateway(monkeypatch)
    ids, _ = rows_of(10)

    def foreground(n, g):
        if n == 2:
            g.state["last_foreground_at"] = g.state["now"] + 5

    gw.on_chat = foreground
    out = run(analysis.run())
    assert out["state"] == "yielded" and len(gw.chats) == 2 and out["done"] == 4 and llm.extra_today("analysis_yield") == 1
    gw.on_chat = None
    gw.state.update(now=gw.state["now"] + 5 + 601)      # 前景が収まって idle_minutes（10 分）たった
    out2 = run(analysis.run())
    assert out2["state"] == "done" and out2["done"] == 6 and len(extracted_ids(ids)) == 10


def test_yields_when_foreground_is_active_or_status_lost(monkeypatch):
    """目的: active_requests が 1 以上になった・status が読めなくなったときも、新しい塊を送らない。根拠: 譲る判定は status が読めないときも安全側。"""
    configure({"parallel": 1})
    gw = FakeGateway(monkeypatch)
    rows_of(6)
    gw.on_chat = lambda n, g: g.state.update(active_requests=1)
    assert run(analysis.run())["state"] == "yielded" and len(gw.chats) == 1
    gw2 = FakeGateway(monkeypatch)
    analysis._gave_up.clear()
    gw2.on_chat = lambda n, g: setattr(g, "status_code", 404)
    assert run(analysis.run())["state"] == "yielded" and len(gw2.chats) == 1


def test_retry_only_the_failed_articles_with_strict_once(monkeypatch):
    """目的: 返事に欠けた記事（番号 2）だけを、strict で 1 回やり直す。やり直しても合格しない記事は、このプロセスの間は選ばない（同じ記事を毎回問わない）。
    根拠: 本番の下ごしらえ（prep._run_batches）と同じ考え・測った台本と同じやり直し。"""
    configure()
    calls = {"n": 0}

    def reply(body, n):
        calls["n"] += 1
        return extract_reply(body["messages"]) if "必ず日本語で" in body["messages"][1]["content"] else extract_reply(body["messages"], drop=(2,))
    gw = FakeGateway(monkeypatch, reply=reply)
    ids, _ = rows_of(2)
    out = run(analysis.run())
    assert out["done"] == 2 and out["calls"] == 2 and out["failed"] == 0 and len(gw.chats) == 2
    assert len([ln for ln in gw.chats[1]["messages"][1]["content"].splitlines() if ln[:1].isdigit() and ". " in ln[:5]]) == 1 and "必ず日本語で" in gw.chats[1]["messages"][1]["content"]
    assert extracted_ids(ids) == set(ids)
    # 2 回やっても返らない記事
    ids2, _ = rows_of(2, tag="h")
    gw.reply = lambda body, n: "{}" if "必ず日本語で" in body["messages"][1]["content"] else extract_reply(body["messages"], drop=(2,))
    out = run(analysis.run())
    assert out["done"] == 1 and out["failed"] == 1 and len(analysis._gave_up) == 1
    before = len(gw.chats)
    assert run(analysis.run())["state"] == "idle" and len(gw.chats) == before


def test_consecutive_failures_stop_the_run(monkeypatch):
    """目的: 通信の失敗が 3 回続いたら、その回をやめる（記事は未済のまま残り、次の回へ）。根拠: つながらないゲートウェイへ全部の塊を送り続けない。"""
    configure({"parallel": 1})
    gw = FakeGateway(monkeypatch)

    async def down(base, body, key, timeout):
        gw.chats.append(body)
        raise llm.LlmUnavailable("ゲートウェイに接続できません: ConnectError")
    monkeypatch.setattr(llm, "_post_gateway", down)
    ids, _ = rows_of(20)
    out = run(analysis.run())
    assert len(gw.chats) == 3 and out["done"] == 0 and extracted_ids(ids) == set()


def test_off_and_no_gateway_do_nothing(monkeypatch):
    """目的: 分析が切・ゲートウェイが使えない（QNAP の既定）・取り出しが切のときは、何もしない（status も見ない）。根拠: 「analysis 切のときは今までどおり」。"""
    gw = FakeGateway(monkeypatch)
    rows_of(2)
    configure({"enabled": False})
    assert run(analysis.run())["state"] == "off"
    configure({"enabled": True}, gateway=False)
    cfg = settings.load()
    cfg["llm"]["gateway"] = {**cfg["llm"]["gateway"], "enabled": False, "base_url": ""}
    settings.save(cfg)
    assert run(analysis.run())["state"] == "off"
    configure(extract_enabled=False)
    assert run(analysis.run())["state"] == "off" and gw.status_calls == 0 and gw.chats == []


# ---- 下ごしらえ・夜の取り出し直しとのすみ分け ----

def test_prep_and_backfill_do_not_extract_when_analysis_is_on(monkeypatch):
    """目的: 分析が入（ゲートウェイが使える）のとき、ふだんの下ごしらえは取り出しを頼まず（訳・話題・概要だけ）、夜の取り出し直しは動かない。切にすれば今までどおり頼む。
    根拠: 取り出しは分析の仕事が空いたときにまとめて行う。二重に取り出さない。"""
    llm.set_key("sk-or-" + "k" * 24)
    configure(night_from=0)
    prompts: list[str] = []

    async def post(base, body, key, timeout):
        prompts.append(body["messages"][1]["content"])
        n = len([ln for ln in prompts[-1].splitlines() if ln[:1].isdigit() and ". " in ln[:5]])
        return chat(json.dumps({str(i): {"ja": f"新しい GPU の記事です {i}", "img": "a graphics card", "topics": ["GPU"]} for i in range(1, n + 1)}, ensure_ascii=False))
    monkeypatch.setattr(llm, "_post_gateway", post)
    ids, rows = rows_of(2)
    assert run(prep.run(rows))["done"] == 2
    assert '"entities"' not in prompts[0] and "- entities" not in prompts[0] and "- ja:" in prompts[0]
    with news_db.session() as db:      # 下ごしらえ済み・取り出しは未済の記事を作る
        for i in ids:
            db.get(NewsItem, i).prep_tries = prep.PREP_DONE
        db.commit()
    assert run(prep.run_backfill()) == {"done": 0, "calls": 0, "error": ""} and len(prompts) == 1
    configure({"enabled": False})
    prompts.clear()
    run(prep.run(rows_of(2, tag="p")[1]))
    assert "- entities" in prompts[0]
    assert run(prep.run_backfill())["calls"] >= 1      # 切なら夜の取り出し直しが動く


# ---- llm.py の入口 ----

def test_gateway_requests_carry_priority_header_and_use_the_lan_gate(monkeypatch):
    """目的: ゲートウェイへのすべての要求（chat・status・load）に X-LLM-Priority: background と鍵が付き、出口は egress.lan_client を通る。status が 404・形違いなら None、load は ready が真のときだけ真。
    根拠: ControlDeck が Noesis の要求を前景として数えないため。新しい出口は作らない（route_verify）。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"active_requests": 0, "background_requests": 1, "last_foreground_at": None, "loaded": [MODEL], "now": 5.0})
        if request.url.path.endswith("/load"):
            return httpx.Response(200, json={"ready": True})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(egress, "lan_client", lambda **kw: httpx.AsyncClient(transport=transport, timeout=kw.get("timeout")))
    configure()
    st = run(llm.gateway_status())
    assert st == {"active_requests": 0, "background_requests": 1, "last_foreground_at": None, "loaded": [MODEL], "now": 5.0}
    assert run(llm.gateway_load("a/b c")) is True
    run(llm._post_gateway(GW_URL, {"model": "m", "messages": []}, GW_KEY, 5))
    assert [r.url.raw_path.decode() for r in seen] == ["/api/v1/llm/v1/status", "/api/v1/llm/v1/models/a%2Fb%20c/load", "/api/v1/llm/v1/chat/completions"]
    assert all(r.headers["X-LLM-Priority"] == "background" and r.headers["Authorization"] == f"Bearer {GW_KEY}" for r in seen)
    # 使えない status
    transport2 = httpx.MockTransport(lambda r: httpx.Response(404, json={}))
    monkeypatch.setattr(egress, "lan_client", lambda **kw: httpx.AsyncClient(transport=transport2))
    assert run(llm.gateway_status()) is None and run(llm.gateway_load(MODEL)) is False
    transport3 = httpx.MockTransport(lambda r: httpx.Response(200, json={"active_requests": "x"}))
    monkeypatch.setattr(egress, "lan_client", lambda **kw: httpx.AsyncClient(transport=transport3))
    assert run(llm.gateway_status()) is None


def test_prep_gateway_call_thinking_off_only_when_set(monkeypatch):
    """目的: ふだんの下ごしらえのゲートウェイ呼び出しは、設定 gateway.thinking が真（既定）なら思考オフの本文を足さず、偽なら足す。
    根拠: Radiance など思考するモデルは足さないと思考が出力枠を使い切るが、Strata の Inkling は Qwen 用の引数で動かないので既定は足さない。"""
    configure()
    bodies: list[dict] = []

    async def post(base, body, key, timeout):
        bodies.append(body)
        return chat(json.dumps({"1": {"ja": "新しい GPU の記事です", "img": "a graphics card", "topics": ["GPU"]}}, ensure_ascii=False))
    monkeypatch.setattr(llm, "_post_gateway", post)
    ids, rows = rows_of(1)
    run(prep.run(rows))
    assert "chat_template_kwargs" not in bodies[0]
    cfg = settings.load()
    cfg["llm"]["gateway"]["thinking"] = False
    settings.save(cfg)
    run(prep.run(rows_of(1, tag="t")[1]))
    assert bodies[1]["chat_template_kwargs"] == {"enable_thinking": False} and bodies[1]["reasoning_effort"] == "none"


# ---- 診断 ----

def test_diagnostics_show_analysis_counts(admin_client, monkeypatch):
    """目的: 診断に、分析が働く設定か・待っている記事の数・今日の走った回・見送った回・譲った回・載せ替えた回・呼び出し・取り出せた記事・直近の回の結果が出る。
    根拠: 譲り方・載せ替えの頻度を見て間隔・閾値を決める（負荷の記録 loadlog の ops にも analysis が出る）。"""
    configure()
    FakeGateway(monkeypatch)
    rows_of(3)
    run(analysis.run())
    sec = admin_client.get("/api/v1/diagnostics").json()["llm"]["analysis"]
    assert sec["active"] and sec["model"] == MODEL and sec["runs"] == 1 and sec["done"] == 3 and sec["calls"] == 2 and sec["last"]["state"] == "done" and sec["waiting"] == 3
    from qnapnewshub import loadlog

    assert "analysis" in loadlog._ops


def test_analysis_works_without_gateway_in_the_prep_chain(monkeypatch):
    """目的: gateway.enabled が偽（ふだんの下ごしらえは OpenRouter だけ）でも、URL があれば分析の取り出しは推論 PC へ流れる。
    根拠: 訳は公開文書なので OpenRouter のまま、物と関係の取り出しだけ推論 PC の Radiance に任せる（2026-11-30 の採用）。gateway.enabled を入にすると訳まで推論 PC が先に担ってしまう。"""
    gw = FakeGateway(monkeypatch)
    ids, _ = rows_of(4)
    configure()
    cfg = settings.load()
    cfg["llm"]["gateway"]["enabled"] = False
    settings.save(cfg)
    assert prep.analysis_active(settings.load()["llm"])
    out = run(analysis.run())
    assert out["state"] == "done" and len(gw.chats) == 2 and extracted_ids(ids) == set(ids)


def test_analysis_sends_the_body_up_to_lead_chars(monkeypatch):
    """目的: 分析の取り出しは本文を llm.analysis.lead_chars（既定 7000）まで送り、ふだんの下ごしらえ（訳）は頭 1500 字のまま。
    根拠: D1 の実測（~/ControlDeck-評価/ の「Radiance の並列数と 1 回の記事数」）で 1500→7000 字にすると物 R 63→71%・物 P は同じ。訳は頭で足りる。"""
    from qnapnewshub import bodies

    gw = FakeGateway(monkeypatch)
    ids, _ = rows_of(2)
    configure()
    asked: list[int] = []

    def leads(item_ids, chars):
        asked.append(chars)
        return {i: ("前半の文。" * 400) + "後半にだけ出るXYZモデル" for i in item_ids}
    monkeypatch.setattr(bodies, "leads", leads)
    out = run(analysis.run())
    assert out["state"] == "done" and asked == [7000]
    prompt = gw.chats[0]["messages"][1]["content"]
    assert "後半にだけ出るXYZモデル" in prompt
    items = [{"id": 1, "title": "t", "summary": "s"}]
    run(prep.attach_leads(items))
    assert asked[-1] == prep.LEAD_CHARS == 1500 and "後半にだけ出るXYZモデル" not in prep._excerpt(items[0])
