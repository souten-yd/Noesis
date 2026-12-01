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

from noesis import analysis, diagnostics, egress, llm, prep, settings, writer
from noesis import db as news_db
from noesis.db import NewsItem
from tests.test_news_llm_prep import chat, rows_of, run

GW_URL = "http://" + ".".join(["192", "168", "0", "10"]) + ":8765/api/v1/llm/v1"      # 見本の私的な IP（LAN）。試験の中だけ
GW_KEY = "gw-" + "k" * 12
MODEL = "qwen3.8-27b-radiance"


def configure(analysis_changes=None, gateway=True, **llm_changes):
    cfg = settings.load()
    cfg["llm"].update(llm_changes)
    if gateway:
        cfg["llm"]["gateway"] = {**cfg["llm"]["gateway"], "enabled": True, "base_url": GW_URL, "model": "auto"}
    cfg["body"] = {**cfg["body"], "analysis_wait_hours": 0}      # 既存の試験は本文を待たない（待つ試験は下の「本文を待つ」が設定を戻す）
    cfg["llm"]["analysis"] = {**cfg["llm"]["analysis"], "relation_pass": False, "verify": False, "verify_add": False, **(analysis_changes or {})}      # 既存の試験は①だけ（②③は下の関係の判定の試験が入にする）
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
    assert cfg["analysis"] == {"enabled": True, "model": "qwen3.8-27b-radiance", "batch": 2, "parallel": 9, "thinking": False, "idle_minutes": 10, "swap_when_idle": True, "max_per_run": 2000, "lead_chars": 7000,
                               "relation_pass": False, "verify": True, "verify_add": True}      # ②は重い（58 記事 123 秒）ので既定は切・③（判定＋足す）が既定の入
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
    analysis._body_use.clear()      # プロセスの中の記録（ほかの試験の分を除く）
    run(analysis.run())
    sec = admin_client.get("/api/v1/diagnostics").json()["llm"]["analysis"]
    assert sec["active"] and sec["model"] == MODEL and sec["runs"] == 1 and sec["done"] == 3 and sec["calls"] == 2 and sec["last"]["state"] == "done" and sec["waiting"] == 3 and sec["body_use"] == {"articles": 3, "with_body": 0, "ratio": 0.0}
    from noesis import loadlog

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
    from noesis import bodies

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


# ---- 関係の判定（②関係を重く見た取り出し・③全文での一括の判定） ----

import re as _re

from noesis import extract, rel_quality
from noesis.db import Entity, Evidence, Relationship

ENTS = [{"name": "Qwen 3.5", "type": "model"}, {"name": "Alibaba", "type": "org"}]
REL1 = [{"subject": "Qwen 3.5", "type": "made_by", "object": "Alibaba", "quote": ""}, {"subject": "Qwen 3.5", "type": "competes", "object": "Alibaba", "quote": ""},
        {"subject": "Qwen 3.5", "type": "cites", "object": "Alibaba", "quote": ""}, {"subject": "other", "type": "uses", "object": "x", "quote": ""}]
REL2 = [{"subject": "Qwen 3.5", "type": "made_by", "object": "Alibaba", "quote": ""}, {"subject": "Qwen 3.5", "type": "uses", "object": "vLLM", "quote": ""},
        {"subject": "Alibaba", "type": "other", "object": "Tencent", "quote": "Alibaba invests in Tencent"}, {"subject": "Qwen 3.5", "type": "uses", "object": "Ghost Engine", "quote": ""}]
VERDICT_OF = {"made_by": "yes", "competes": "partial", "cites": "no", "other": "yes"}      # uses は端で変える（vLLM yes・Ghost Engine no）
ADDED = [{"subject": "Qwen 3.5", "type": "supports", "object": "Alibaba", "quote": "Qwen 3.5 supports Alibaba"}, {"subject": "Qwen 3.5", "type": "supports", "object": "vLLM", "quote": "Qwen 3.5 supports vLLM"}]


def _count(messages):
    return len([ln for ln in messages[1]["content"].splitlines() if ln[:1].isdigit() and ". " in ln[:5] and "主語「" not in ln])


def pipeline_reply(*, verify_ok=True, ents2=None):
    """①②③を見分けて返す偽の返事。③は候補の行を読み、述語ごとの判定（VERDICT_OF）を返す。"""
    def reply(body, n):
        text = body["messages"][1]["content"]
        if "照合" in body["messages"][0]["content"]:
            if not verify_ok:
                return "これは JSON ではありません"
            rows = _re.findall(r"^(\d+)\. 主語「(.*?)」 述語 (\w+) 目的語「(.*?)」", text, _re.M)
            judge = {k: ("yes" if o == "vLLM" else "no") if t == "uses" else VERDICT_OF.get(t, "no") for k, s, t, o in rows}
            return json.dumps({"judge": judge, "add": ADDED}) if '"judge"' in text else json.dumps(judge)
        heavy = "漏らさず" in text
        rec = {"entities": ents2 if (heavy and ents2) else ENTS, "facts": [], "relations": REL2 if heavy else REL1[:3]}
        return json.dumps({str(i): rec for i in range(1, _count(body["messages"]) + 1)})
    return reply


def rel_rows():
    writer.flush("test")
    with news_db.session() as db:
        names = {e.id: e.name for e in db.scalars(select(Entity))}
        out = {}
        for r in db.scalars(select(Relationship).where(Relationship.type != "co_occurs")):
            ev = db.scalars(select(Evidence).where(Evidence.relationship_id == r.id)).first()
            out[(names[r.subject_id], r.type, names[r.object_id])] = (ev.verdict, r.confidence, r.activity_version)
        return out


def test_verify_pipeline_yes_kept_partial_no_demoted_added_and_other(monkeypatch):
    """目的: ①→③の流れ。yes は文脈に出す側の確かさ（kg.REL_SHOW_MIN 以上）で保存・partial と no は消さずに REL_SHOW_MIN 未満・判定は evidences.verdict に・判定した版が activity_version に残る。
    ③が足させた関係（引用つき）も入る。呼び出しは 2 記事の塊で ①1＋③2（記事ごと）＝3 回。②は切（既定）なので呼ばない。
    根拠: 利用者 2026-12-01「②は重いので③に足すモードを入れる」。判定は消さない（地図に薄く出る今の作り）。"""
    from noesis import kg

    configure({"verify": True, "verify_add": True})
    gw = FakeGateway(monkeypatch, reply=pipeline_reply())
    ids, _ = rows_of(2)
    out = run(analysis.run())
    assert out["state"] == "done" and len(gw.chats) == 3 and out["calls1"] == 1 and out["calls3"] == 2 and out.get("calls2", 0) == 0
    rows = rel_rows()
    ver = f"{extract.PROMPT_VERSION}+{analysis.VERIFY_V}"
    v, c, version = rows[("Qwen 3.5", "made_by", "Alibaba")]
    assert v == "yes" and c >= kg.REL_SHOW_MIN and version == ver
    for key, verdict in ((("Qwen 3.5", "competes", "Alibaba"), "partial"), (("Qwen 3.5", "cites", "Alibaba"), "no")):
        assert key in rows and rows[key][0] == verdict and rows[key][1] < kg.REL_SHOW_MIN      # 消さずに文脈に出ない側へ
    assert not any(k[1] == "uses" for k in rows)      # ②が切なので ②だけの関係（uses）は無い
    assert rows[("Qwen 3.5", "supports", "Alibaba")][0] == "yes" and rows[("Qwen 3.5", "supports", "Alibaba")][1] >= kg.REL_SHOW_MIN      # 足した関係は引用の原文検査を通れば入る（端が①の物にある）
    assert ("Qwen 3.5", "supports", "vLLM") not in rows      # ③が足した関係の端が①の物に無い（種類も分からない）なら捨てる（物 P を守る）
    assert llm.extra_today("analysis_verdict_yes") >= 2 and llm.extra_today("analysis_verdict_partial") == 2 and llm.extra_today("analysis_verdict_no") == 2
    assert llm.extra_today("analysis_calls3") == 2 and llm.extra_today("analysis_ms3") >= 0


def test_relation_pass_union_dedupes_and_other_only_when_yes(monkeypatch):
    """目的: ②を入にすると ①②の関係を（主語・述語・目的語）の重複を除いて和にして③で判定する（made_by は 1 本）。②だけの関係の端が①の物に無いとき、yes で②が種類つきで書いた物だけ足し（vLLM・Tencent）、②が書いていない no の端は捨てる（Ghost Engine）。
    other は yes のものだけ残る。呼び出しは ①1＋②1＋③2＝4。根拠: 端の扱いは analysis.py の docstring。物は①のまま保ちつつ、判定で確かめた関係を失わない。"""
    configure({"relation_pass": True, "verify": True, "verify_add": False})
    gw = FakeGateway(monkeypatch, reply=pipeline_reply(ents2=ENTS + [{"name": "vLLM", "type": "software"}, {"name": "Tencent", "type": "org"}]))
    rows_of(2)
    out = run(analysis.run())
    assert len(gw.chats) == 4 and (out["calls1"], out["calls2"], out["calls3"]) == (1, 1, 2)
    rows = rel_rows()
    assert ("Qwen 3.5", "uses", "vLLM") in rows and rows[("Qwen 3.5", "uses", "vLLM")][0] == "yes"
    assert ("Alibaba", "other", "Tencent") in rows and rows[("Alibaba", "other", "Tencent")][0] == "yes"
    assert ("Qwen 3.5", "uses", "Ghost Engine") not in rows      # 端が①の物に無く no → 捨てる
    assert sum(1 for k in rows if k[1] == "made_by") == 1
    with news_db.session() as db:
        assert db.scalar(select(Entity).where(Entity.name == "vLLM")).type == "software"      # ②が書いた種類で足す
    assert out["rel_added2"] >= 2


def test_verify_failure_keeps_only_the_first_pass_relations(monkeypatch):
    """目的: ③の返事が壊れたとき、①の関係だけを今までどおり（判定なし・確かさも今までどおり）保存し、②だけの関係・足した関係は入れない。取り出しの記事は済みになる。
    根拠: 利用者の指定（判定の失敗は安全側）。"""
    configure({"relation_pass": True, "verify": True, "verify_add": True})
    FakeGateway(monkeypatch, reply=pipeline_reply(verify_ok=False))
    ids, _ = rows_of(2)
    out = run(analysis.run())
    assert out["done"] == 2 and out["verify_fail"] == 2
    rows = rel_rows()
    assert {k[1] for k in rows} <= {"made_by", "competes", "cites"} and all(v[0] == "" and v[2] == extract.PROMPT_VERSION for v in rows.values())
    assert ("Qwen 3.5", "made_by", "Alibaba") in rows


def test_switches_off_means_first_pass_only(monkeypatch):
    """目的: relation_pass・verify を切にすれば今までどおり（呼び出しは塊ごとに ① 1 回だけ・判定なし）。②だけを入にして verify を切にした場合は、端が①の物にある②の関係だけを判定なしで足す。
    根拠: 設定で切にできること（利用者の指定）。"""
    configure({})
    gw = FakeGateway(monkeypatch, reply=pipeline_reply())
    rows_of(2)
    run(analysis.run())
    assert len(gw.chats) == 1 and all(v[0] == "" for v in rel_rows().values())


def test_unverified_relation_pass_drops_new_ends_and_other(monkeypatch):
    configure({"relation_pass": True})
    gw = FakeGateway(monkeypatch, reply=pipeline_reply())
    rows_of(2)
    run(analysis.run())
    rows = rel_rows()
    assert len(gw.chats) == 2 and not any(k[1] in ("other", "uses") for k in rows) and all(v[0] == "" for v in rows.values())      # 端が物に無い・other は判定が無ければ入れない


def test_parse_verify_and_union_helpers():
    """目的: ③の返事の読み（範囲外の番号・三つ以外の値は無かったことに・壊れた形は ValueError）と、和の重複除去（competes は向きを問わない）。根拠: 判定の安全側の動き。"""
    assert analysis.parse_verify('```json\n{"1": "YES", "2": "maybe", "9": "yes"}\n```', 2, False) == ({1: "yes"}, [])
    assert analysis.parse_verify('{"judge": {"1": "no"}, "add": [{"subject": "a"}]}', 1, True) == ({1: "no"}, [{"subject": "a"}])
    with pytest.raises(ValueError):
        analysis.parse_verify("nothing", 1, False)
    a = {"subject": "A", "type": "competes", "object": "B"}
    b = {"subject": "b", "type": "competes", "object": "a"}
    assert len(analysis.union_relations([("1", a)], [("2", b)])) == 1


def test_verdict_conf_overrides_rq2_gate_both_ways():
    """目的: 判定は rq2 の関門より優先する。yes は関門で落ちた確かさ（FAIL）を文脈に出す側へ上げ、partial・no は関門を通った確かさも文脈に出さない側へ下げる。判定なしは変えない。根拠: rel_quality.verdict_conf の docstring。"""
    from noesis import kg

    fail, ok = rel_quality.evidence_conf(rel_quality.FAIL_SCORE), rel_quality.evidence_conf(0.9)
    assert fail < kg.REL_SHOW_MIN <= rel_quality.verdict_conf("yes", fail) and rel_quality.verdict_conf("yes", ok) == ok
    assert rel_quality.verdict_conf("partial", ok) < kg.REL_SHOW_MIN and rel_quality.verdict_conf("no", ok) < kg.REL_SHOW_MIN and rel_quality.verdict_conf("", ok) == ok


def test_diagnostics_show_stage_calls_and_verdicts(admin_client, monkeypatch):
    """目的: 診断に ①②③の呼び出し数と時間・判定の内訳・足した関係の数・設定が出る。根拠: 利用者の指定（負荷を見て判断する）。"""
    configure({"verify": True, "verify_add": True})
    FakeGateway(monkeypatch, reply=pipeline_reply())
    rows_of(2)
    run(analysis.run())
    sec = admin_client.get("/api/v1/diagnostics").json()["llm"]["analysis"]
    assert sec["calls1"] == 1 and sec["calls3"] == 2 and sec["verdict_partial"] == 2 and sec["verify"] is True and sec["relation_pass"] is False and "ms1" in sec and sec["rel_added"] >= 1


# ---- 本文を待ってから分析する（2026-12-01） ----

def _body_wait(hours=6, **body):
    cfg = settings.load()
    cfg["body"] = {**cfg["body"], "analysis_wait_hours": hours, **body}
    settings.save(cfg)


def _item(url, *, kind="news", published=None, body_state=0, dup_of=None, title="t"):
    from datetime import datetime, timezone

    from tests.test_news import add

    i = add(url, title=title, kind=kind, published=published or datetime.now(timezone.utc))
    with news_db.session() as db:
        row = db.get(NewsItem, i)
        row.body_state, row.dup_of = body_state, dup_of
        db.commit()
    return i


def test_analysis_waits_for_body_but_not_too_long(monkeypatch):
    """目的: 本文の取得を待っている新着は分析しない。分析の対象は 取得を試し終えた（成功も失敗も）・取得の対象外（news 以外・重複・news.google.com・http でない）・公開から待ち時間（既定 6 時間）たった記事。
    根拠: 判定済みの記事に本文が 1 件も無く、題＋抜粋だけで取り出していた（2026-12-01 の網羅率の評価）。本文を待ちすぎて分析が止まらないよう時間で打ち切る。"""
    from datetime import datetime, timedelta, timezone

    configure()
    _body_wait()
    now = datetime.now(timezone.utc)
    fresh = _item("https://w.test/fresh")                                                  # 待つ
    ok = _item("https://w.test/ok", body_state=1)                                          # 本文あり
    failed = _item("https://w.test/failed", body_state=2)                                  # 取得に失敗＝試し終えた
    old = _item("https://w.test/old", published=now - timedelta(hours=7))                  # 6 時間たった
    almost = _item("https://w.test/almost", published=now - timedelta(hours=5))            # まだ待つ
    gnews = _item("https://news.google.com/rss/x")                                         # 取得の対象外
    other = _item("https://w.test/blog", kind="blog")                                      # news 以外は取得しない
    dup = _item("https://w.test/dup", dup_of=ok)                                           # 重複は取得しない
    got = {r["id"] for r in analysis._candidates(100)}
    assert got == {ok, failed, old, gnews, other, dup} and fresh not in got and almost not in got
    _body_wait(0)                                                                          # 待ち時間 0・本文の取得が切・上限 0 なら待たない
    assert fresh in {r["id"] for r in analysis._candidates(100)}
    for changes in ({"enabled": False}, {"per_day": 0}):
        _body_wait(6, **changes)
        assert fresh in {r["id"] for r in analysis._candidates(100)}


def test_analysis_uses_body_when_present_and_excerpt_otherwise(monkeypatch):
    """目的: 本文のある記事は本文を、無い記事（待ち時間が過ぎた）は題＋抜粋を分析に送る。診断に、直近 24 時間の分析の記事のうち本文を使えた割合が出る。"""
    from datetime import datetime, timedelta, timezone

    from noesis import bodies

    gw = FakeGateway(monkeypatch)
    configure()
    _body_wait()
    a = _item("https://w.test/a", body_state=1, title="WITHBODY")
    b = _item("https://w.test/b", published=datetime.now(timezone.utc) - timedelta(hours=8), title="NOBODY")
    _item("https://w.test/c")                                                               # 待つ記事は送らない
    monkeypatch.setattr(bodies, "leads", lambda ids, chars: {a: "本文のみにある語ZZZ"})
    analysis._body_use.clear()
    out = run(analysis.run())
    assert out["state"] == "done" and extracted_ids([a, b]) == {a, b}
    sent = "\n".join(c["messages"][1]["content"] for c in gw.chats)
    assert "本文のみにある語ZZZ" in sent and "NOBODY" in sent and "https://w.test/c" not in sent
    assert analysis.body_use() == {"articles": 2, "with_body": 1, "ratio": 0.5}
    assert analysis.body_use(now=__import__("time").time() + 25 * 3600) == {"articles": 0, "with_body": 0, "ratio": None}


def test_body_candidates_prefer_articles_waiting_for_analysis_and_defaults():
    """目的: 本文の取得の順番は、分析を待っている記事（extract_v=0）を重要度に足して優先する。既定は per_day 2,000・per_minute 6・分析の待ち 6 時間。
    根拠: 本文が先に取れれば分析が本文を使える。取得の上限・同じホストへの 3 秒は変えない。"""
    from datetime import datetime, timezone

    from noesis import bodies

    now = datetime.now(timezone.utc)
    done = _item("https://p.test/done", published=now)
    waiting = _item("https://p.test/waiting", published=now)
    with news_db.session() as db:
        db.get(NewsItem, done).extract_v = 1
        db.commit()
        got = bodies.candidates(db, 10, now)
    assert [c["id"] for c in got] == [waiting, done] and got[0]["score"] - got[1]["score"] >= bodies.ANALYSIS_BONUS - 0.01
    cfg = settings.load()["body"]
    assert cfg == {"enabled": True, "per_day": 2000, "per_minute": 6, "analysis_wait_hours": 6} and bodies.HOST_PACE == 3.0


# ---- ①の関係の指示文（列挙は全部・other を許す。既定は切） ----

ENUM_REL = [{"subject": "Qwen 3.5", "type": "made_by", "object": "Alibaba", "quote": ""}, {"subject": "Alibaba", "type": "other", "object": "Tencent", "quote": "Alibaba partners with Tencent"}]


def _enum_reply(body, n):
    text = body["messages"][1]["content"]
    if "照合" in body["messages"][0]["content"]:
        rows = _re.findall(r"^(\d+)\. 主語「(.*?)」 述語 (\w+) 目的語「(.*?)」", text, _re.M)
        return json.dumps({k: "yes" for k, *_ in rows})
    return json.dumps({str(i): {"entities": ENTS + [{"name": "Tencent", "type": "org"}], "facts": [], "relations": ENUM_REL} for i in range(1, _count(body["messages"]) + 1)})


def test_enum_prompt_is_off_by_default_and_changes_only_the_relation_rule():
    """目的: ①の関係の指示文（列挙は 1 つずつ全部・型 other を許す）は既定では使わない。使うとき（enum_rel）は relations の行だけが変わり、物・fact の指示は同じ。
    根拠: 2026-12-01 の実測（~/ControlDeck-評価/2026-12-01-関係の取り出しの改善（列挙・other・物の補い）.md）で、R は増えるが新しい関係の事実 P が約 75% と元（約 90%）より下がったため既定は切。"""
    items = [{"id": 1, "title": "t", "source": "s", "summary": "x"}]
    base, enum = prep.build_prompt(items, extract_only=True), prep.build_prompt(items, extract_only=True, enum_rel=True)
    assert analysis.ENUM_PROMPT is False
    assert "other は使わない" in base and "1 つずつ全部書く" not in base
    assert "1 つずつ全部書く" in enum and "other＝協業" in enum and "other は使わない" not in enum
    keep = lambda t: [ln for ln in t.splitlines() if not ln.startswith("- relations:")]
    assert keep(base) == keep(enum)


@pytest.mark.parametrize("verify,expect_other", [(True, True), (False, False)])
def test_enum_prompt_keeps_other_only_when_the_judge_says_yes(monkeypatch, verify, expect_other):
    """目的: 指示文を入にしたとき、型 other は③が yes にしたものだけ残る。③が無い設定では other を残さない（確かめられないため）。"""
    monkeypatch.setattr(analysis, "ENUM_PROMPT", True)
    FakeGateway(monkeypatch, reply=_enum_reply)
    configure({"verify": verify, "verify_add": False})
    rows_of(1)
    assert run(analysis.run())["state"] == "done"
    types = {k[1] for k in rel_rows()}
    assert ("other" in types) is expect_other and "made_by" in types
