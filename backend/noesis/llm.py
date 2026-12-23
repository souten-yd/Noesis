"""ニュースが使う外部の LLM（OpenRouter の chat completions を httpx で直接呼ぶ）。下ごしらえ・まとめ・一言要約が使う。

- ControlDeck のゲートウェイは無い。鍵は設定の API で入れ（secretbox で暗号化して置き場に）、ここで開いて Authorization に載せる。
  鍵の本文はログにも応答にも例外の文にも出さない（呼び出し側へ返すのは「鍵が未設定」「HTTP 状態」だけ）。
- 送るのは記事の題・抜粋・出どころ（公開情報）と、まとめの重点（利用者が書いた文）だけ。
- 回数の上限（無料のモデルの上限に当たる前に自分で止める）: 1 日（既定 800 回。日が変われば 0）と 1 分（既定 15 回。超えそうなら空くまで待つ）。
  HTTP の要求 1 回を 1 回と数える（混み合いのやり直しも数える）。1 日の上限に達したら LlmDailyLimit（次の日まで何も送らない）。
- 用途ごとの割り当て（設定 llm.quota。既定: 下ごしらえと取り出し prep 300・要約 gist 150・まとめ digest 20・知識カード card 150・傾向の解説 trend 10・イベントの要約 event 100・予備 spare 70。
  合計が 1 日の上限を超えない）。自分の割り当てを使い切った用途は予備から借りる。予備も尽きたら LlmQuotaLimit。
  夜（night_from 時以降）は、使い残した割り当ての合計までを、後回しの仕事 backfill（古い記事の取り出し直し）が使える。
- 混み合い（429・temporarily rate-limited など）は 20・60・120 秒待って最大 3 回やり直す。待っても変わらない失敗（鍵が無効・モデルが無い）はやり直さない。
- **ControlDeck のゲートウェイ**（OpenAI 互換。設定 llm.gateway・鍵 gateway_key）も行き先の 1 つ（モデル名は "gateway:<名前>"）。1 日の上限・用途ごとの割り当ては OpenRouter にだけ掛け、
  （出口は egress の関所: OpenRouter は egress.guarded_client、ゲートウェイは egress.lan_client。LLM の呼び出しの入口は complete と trial_complete だけ）
  ゲートウェイには 1 分の上限（gateway.minute_limit）と同時 1 本だけを掛ける。URL は設定の値だけを使う（記事の中の URL からは決して呼ばない。LAN の私的な IP も許す）。
  つながらない（接続できない・時間切れ・5xx）と分かったら gateway.cooldown_minutes の間は順番から外す（llm_models.gateway_down）。
- 使った回数・失敗の理由は stats() で設定の画面へ出す（用途別 prep・digest・gist）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime

from noesis import egress, net, secretbox
from noesis.knowledge import guard as vault_guard
from noesis.config import data_dir

logger = logging.getLogger("noesis.llm")

CALLER = "news"
KEY_NAME = "openrouter_key"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
TIMEOUT_SECONDS = 120
DEFAULT_DAILY_LIMIT = 800
DEFAULT_MINUTE_LIMIT = 15
DEFAULT_QUOTA = {"prep": 300, "gist": 150, "digest": 20, "card": 130, "trend": 10, "event": 100, "resolve": 40, "spare": 50}
QUOTA_LABELS = {"prep": "下ごしらえと取り出し", "gist": "要約", "digest": "まとめ", "card": "知識カード", "trend": "傾向の解説", "event": "イベントの要約", "resolve": "名寄せの判定", "spare": "予備"}
DEFAULT_NIGHT_FROM = 21
GATEWAY_KEY_NAME = "gateway_key"
GATEWAY_PREFIX = "gateway:"
DEFAULT_GATEWAY = {"enabled": False, "base_url": "", "model": "auto", "first": True, "only": False, "batch": 10, "timeout_seconds": 300, "minute_limit": 6, "cooldown_minutes": 10, "thinking": True}      # thinking: True＝モデルの既定のまま（思考オフの引数を送らない。Strata の Inkling は Qwen 用の引数で動かない）。Radiance をふだんの下ごしらえに使うときは偽に
# relation_pass＝②関係を重く見た追加の取り出し（重い。58 記事 123 秒）・verify＝③全文での一括の判定・verify_add＝③で候補に無い関係も足させる（②の代わり。58 記事 59 秒）
# 分析用の取り出し（analysis.py）。2026-11-30 の実測（~/ControlDeck-評価/ の Radiance の並列数と 1 回の記事数）の採用値: 取り出しだけ・思考オフ・1 回 2 記事。並列は 12-01 の再測定（max_num_seqs を替えて再起動）で 9（8: 65・9: 81・20: 80 記事/分）
DEFAULT_ANALYSIS = {"enabled": True, "model": "qwen3.8-27b-radiance", "batch": 2, "parallel": 9, "thinking": False, "idle_minutes": 10, "swap_when_idle": True, "max_per_run": 2000, "lead_chars": 7000,
                    "relation_pass": False, "verify": True, "verify_add": True}      # lead_chars: 本文を送る文字数（D1 の実測: 1500→7000 で物 R 63→71%・P 同じ）
USAGE_HEADER = "X-LLM-Usage"          # 用途の名乗り（ControlDeck の「用途ごとの割り当て」が、Noesis の要求をどの機械で動かすかを決める。2026-12-21）
PRIORITY_HEADER = "X-LLM-Priority"      # ControlDeck のゲートウェイが、前景（チャット・開発）と数えない要求の印
THINKING_OFF = {"chat_template_kwargs": {"enable_thinking": False}, "reasoning": {"enabled": False}, "reasoning_effort": "none"}      # 思考するモデル（Radiance など）の思考を切る本文（足さないと思考が出力枠を使い切って本文が空になる）
MAX_MINUTE_WAIT = 65.0
PURPOSES = ("prep", "digest", "gist", "card", "trend", "event", "resolve", "backfill")
QUOTA_PURPOSES = ("prep", "gist", "digest", "card", "trend", "event", "resolve")


class LlmNotAllowed(RuntimeError):
    """鍵が未設定など、いまは送らない（待っても変わらない）。"""


class LlmUnavailable(RuntimeError):
    """LLM が使えない・失敗した（呼び出し側は元の題と抜粋・見出しの一覧のままにする）。"""


class LlmHttpError(LlmUnavailable):
    """HTTP の状態が 400 以上で返った（評価の入口 trial_complete が、状態つきで投げる。400・422 は構造化出力の断りの判定に使う）。"""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class LlmDailyLimit(LlmUnavailable):
    """1 日の回数の上限に達した（次の日まで送らない）。"""


class LlmQuotaLimit(LlmDailyLimit):
    """その用途の割り当て（と予備）を使い切った・夜の後回しの枠が無い（呼び出し側は、1 日の上限と同じく「後で」とする）。"""


# ---- 鍵 ----

def key_is_set() -> bool:
    return secretbox.has_secret(KEY_NAME)


def set_key(value: str) -> None:
    value = str(value or "").strip()
    if not 8 <= len(value) <= 300 or re.search(r"\s", value) or not value.isascii():
        raise ValueError("鍵の形が違います（空白なし・8〜300 文字の英数字記号）")
    secretbox.set_secret(KEY_NAME, value)


def delete_key() -> bool:
    return secretbox.delete_secret(KEY_NAME)


def is_gateway(model: str) -> bool:
    return model.startswith(GATEWAY_PREFIX)


def gateway_key_is_set() -> bool:
    return secretbox.has_secret(GATEWAY_KEY_NAME)


def set_gateway_key(value: str) -> None:
    value = str(value or "").strip()
    if not 4 <= len(value) <= 400 or re.search(r"\s", value) or not value.isascii():
        raise ValueError("鍵の形が違います（空白なし・4〜400 文字の英数字記号）")
    secretbox.set_secret(GATEWAY_KEY_NAME, value)


def delete_gateway_key() -> bool:
    return secretbox.delete_secret(GATEWAY_KEY_NAME)


# ---- 回数 ----

_lock = threading.Lock()
_recent: deque[float] = deque()
_gw_recent: deque[float] = deque()      # ゲートウェイの 1 分の窓（OpenRouter の窓とは別）
_sleep = asyncio.sleep          # 試験が差し替える
_clock = time.monotonic


def _counter_path():
    return data_dir() / "news" / "llm-calls.json"


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


_mem: dict[str, dict] = {}       # 置き場ごとの、今日の回数（メモリが正。ファイルへは Write Coordinator がまとめて書く）
MODEL_STATS: dict[str, dict] = {}      # モデルごとの今日の成功・失敗・429・時間・日本語の率（メモリだけ。診断が見る。日が変わると前の日の要約を 1 回保存して空にする）
_model_day = [_today()]
USE_BY_PURPOSE_MODEL: dict[str, int] = {}


def _fresh() -> dict:
    return {"day": _today(), **{p: 0 for p in PURPOSES}, "spare_used": 0, "gateway": 0, "failed": 0, "last_error": ""}


def _read() -> dict:
    key = str(_counter_path())
    raw = _mem.get(key)
    if raw is None:
        try:
            raw = json.loads(_counter_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        _mem[key] = raw if isinstance(raw, dict) else {}
        raw = _mem[key]
    if raw.get("day") != _today():
        raw = _mem[key] = _fresh()
    return raw


def _write(raw: dict) -> None:
    """回数はメモリに持ち、ファイルへはまとめ書きのときに（最後の値を）書く。"""
    from noesis import writer

    path = _counter_path()
    _mem[str(path)] = raw
    snapshot = json.dumps(raw, ensure_ascii=False)

    def do() -> None:
        writer.write_file(path, snapshot, name="llm.counter", user=False)

    writer.get().stage_state("llm-calls", do)


def adopt_usage(remote: dict) -> bool:
    """正本の今日の回数（割り当ての消費）を手元へ（写しの同期）。同じ日なら項目ごとに大きい方を取る＝減らない（切り替えた日に 1 日の上限を超えない）。違う日は何もしない。変えたら True。"""
    if not isinstance(remote, dict) or remote.get("day") != _today():
        return False
    raw = _read()
    merged = dict(raw)
    for k, v in remote.items():
        if k in ("day", "last_error"):
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            have = raw.get(k, 0)
            merged[k] = max(v, have if isinstance(have, (int, float)) else 0)
    if merged == raw:
        return False
    _write(merged)
    return True


def _roll_models() -> None:
    """日が変わっていたら、前の日のモデルごとの要約を 1 回だけ保存して、今日の分を空にする。"""
    today = _today()
    if _model_day[0] == today:
        return
    old, _model_day[0] = _model_day[0], today
    snapshot = {m: dict(row) for m, row in MODEL_STATS.items()}
    MODEL_STATS.clear()
    try:
        from noesis import llm_models

        llm_models.save_daily(old, snapshot)
    except Exception:  # noqa: BLE001 - 診断の保存の失敗で本線を止めない
        logger.exception("モデルごとの 1 日の要約を保存できませんでした")


def _row(model: str) -> dict:
    _roll_models()
    return MODEL_STATS.setdefault(model, {"ok": 0, "fail": 0, "rate_limited": 0, "ms_total": 0, "ja_ok": 0, "ja_total": 0, "quality_fail": 0, "truncated": 0})


def note_model(model: str, *, ok: bool, status: int | None = None, ms: int = 0) -> None:
    """モデルごとの成否（診断）。429 は混み合いの数。"""
    row = _row(model)
    row["ok" if ok else "fail"] += 1
    row["ms_total"] += ms
    if ok:
        row["last_ok"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if status == 429:
        row["rate_limited"] += 1


def finish_reason(text: str) -> str:
    """OpenAI 互換の答え（生の本文）の choices[0].finish_reason。読めなければ空。"""
    try:
        return str(json.loads(text)["choices"][0].get("finish_reason") or "")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return ""


def note_finish(model: str, text: str) -> None:
    """出力の上限で切れた答え（finish_reason=length・「length」の別名 max_tokens）を数える（診断 truncated）。切れた JSON は下ごしらえが捨てるので、原因の切り分けに要る（2026-11-30）。"""
    if finish_reason(text) in ("length", "max_tokens"):
        row = _row(model)
        row["truncated"] = row.get("truncated", 0) + 1


def note_quality(model: str, *, ja_ok: int, ja_total: int, batch_ok: bool) -> None:
    """検査の結果（下ごしらえ）。日本語で返った記事の数・送った記事の数。1 回の呼び出しが検査に落ちたら quality_fail。"""
    row = _row(model)
    row["ja_ok"] += ja_ok
    row["ja_total"] += ja_total
    if not batch_ok:
        row["quality_fail"] += 1


def calls_today(purpose: str | None = None) -> int:
    raw = _read()
    return int(raw.get(purpose, 0)) if purpose else sum(int(raw.get(p, 0)) for p in PURPOSES)


def extra_today(key: str) -> int:
    """用途の割り当てとは別に数える今日の回数（例: gleaning の呼び出し。1 日の上限用）。日付が変われば 0。"""
    return int(_read().get(key, 0))


def count_extra(key: str, n: int = 1) -> None:
    _count(key, n)


def _count(purpose: str, n: int = 1) -> None:
    with _lock:
        raw = _read()
        raw[purpose] = int(raw.get(purpose, 0)) + n
        _write(raw)


def _record_failure(message: str) -> None:
    with _lock:
        raw = _read()
        raw["failed"] = int(raw.get("failed", 0)) + 1
        raw["last_error"] = message[:200]
        _write(raw)


def default_quota(daily_limit: int) -> dict[str, int]:
    """設定に割り当てが無いとき（古い設定）: 既定の割合を 1 日の上限に合わせて縮める。合計は上限を超えない。"""
    if daily_limit >= sum(DEFAULT_QUOTA.values()):
        return dict(DEFAULT_QUOTA)
    scaled = {k: DEFAULT_QUOTA[k] * daily_limit // sum(DEFAULT_QUOTA.values()) for k in DEFAULT_QUOTA}
    scaled["spare"] += daily_limit - sum(scaled.values())
    return scaled


def leftover(raw: dict, quota: dict[str, int]) -> int:
    """使い残した割り当ての合計（予備の残りを含む）。夜の後回しの仕事が使える上限。"""
    free = sum(max(0, int(quota.get(p, 0)) - int(raw.get(p, 0))) for p in QUOTA_PURPOSES)
    return free + max(0, int(quota.get("spare", 0)) - int(raw.get("spare_used", 0)))


def check_budget(raw: dict, purpose: str, *, daily: int, quota: dict[str, int], hour: int, night_from: int) -> tuple[bool, bool, str]:
    """(通すか, 予備から借りるか, 断る理由)。純粋な判定（試験が直接呼ぶ）。"""
    if sum(int(raw.get(p, 0)) for p in PURPOSES) >= daily:
        return False, False, f"1 日の上限（{daily} 回）に達したため、明日まで送りません"
    if purpose == "backfill":
        if hour < night_from:
            return False, False, f"後回しの仕事は {night_from} 時以降にだけ使います"
        if int(raw.get("backfill", 0)) >= leftover(raw, quota):
            return False, False, "使い残した枠を使い切りました"
        return True, False, ""
    if int(raw.get(purpose, 0)) < int(quota.get(purpose, 0)):
        return True, False, ""
    if int(raw.get("spare_used", 0)) < int(quota.get("spare", 0)):
        return True, True, ""
    return False, False, f"{QUOTA_LABELS.get(purpose, purpose)}の 1 日の割り当て（{quota.get(purpose, 0)} 回）と予備を使い切ったため、明日まで送りません"


def stats(daily_limit: int | None = None, minute_limit: int | None = None) -> dict:
    """設定の画面へ出す、今日使った回数（用途ごと）・割り当て・失敗の数と直近の理由。"""
    _roll_models()
    cfg = _cfg()
    daily_limit = cfg["daily"] if daily_limit is None else daily_limit
    minute_limit = cfg["per_minute"] if minute_limit is None else minute_limit
    raw = _read()
    quota = cfg["quota"] if daily_limit == cfg["daily"] else default_quota(daily_limit)
    return {"day": raw["day"], "calls": {p: int(raw.get(p, 0)) for p in PURPOSES}, "total": calls_today(), "daily_limit": daily_limit,
            "minute_limit": minute_limit, "failed": int(raw.get("failed", 0)), "last_error": str(raw.get("last_error", "")), "key_set": key_is_set(),
            "quota": quota, "gateway_calls": int(raw.get("gateway", 0)), "gateway_key_set": gateway_key_is_set(), "spare_used": int(raw.get("spare_used", 0)), "night_from": cfg["night_from"], "leftover": leftover(raw, quota)}


async def _reserve(purpose: str, cfg: dict) -> None:
    """要求を 1 回出す前に呼ぶ。1 日の上限・用途の割り当てなら例外、1 分の上限なら空くまで待つ。通ったら数える。"""
    while True:
        wait = 0.0
        with _lock:
            raw = _read()
            ok, spare, why = check_budget(raw, purpose, daily=cfg["daily"], quota=cfg["quota"], hour=datetime.now().hour, night_from=cfg["night_from"])
            if not ok:
                total = sum(int(raw.get(p, 0)) for p in PURPOSES)
                raise (LlmDailyLimit if total >= cfg["daily"] else LlmQuotaLimit)(why)
            now = _clock()
            while _recent and now - _recent[0] >= 60:
                _recent.popleft()
            if len(_recent) < cfg["per_minute"]:
                _recent.append(now)
                raw[purpose] = int(raw.get(purpose, 0)) + 1
                if spare:
                    raw["spare_used"] = int(raw.get("spare_used", 0)) + 1
                _write(raw)
                return
            wait = min(60 - (now - _recent[0]) + 0.1, MAX_MINUTE_WAIT)
        await _sleep(wait)


def reset_minute_window() -> None:
    with _lock:
        _recent.clear()
        _gw_recent.clear()


# ---- 呼び出し ----

RETRY_DELAYS = (20.0, 60.0, 120.0)
_BUSY = re.compile(r"429|rate[ -]?limit|temporarily|too many requests|overloaded|retry shortly|混み合|混雑|503|502", re.IGNORECASE)


def is_busy(message: str) -> bool:
    """一時的な混み合いの失敗か（待てば通る見込みがある）。"""
    return bool(_BUSY.search(message or ""))


def _cfg() -> dict:
    """設定から 1 日・1 分の上限・用途ごとの割り当て・夜の始まりの時。"""
    from noesis import settings

    cfg = settings.load()["llm"]
    return {"daily": cfg["daily_limit"], "per_minute": cfg["minute_limit"], "quota": cfg["quota"], "night_from": cfg["night_from"], "gateway": cfg["gateway"]}


def _refuse_vault(payload) -> None:
    """守る資料（金庫）を読んだ処理・金庫の印のある文字列は LLM へ送らない（knowledge/guard.py。LLM の呼び出しの入口はここだけ）。"""
    try:
        vault_guard.check_llm_payload(payload)
    except vault_guard.VaultRefused as exc:
        raise LlmNotAllowed(str(exc)) from None


def _refuse_paused() -> None:
    """「AI の作業をまとめて止める」（設定 llm.paused。ai_tasks.py）。鍵が無いときと同じ扱い（待っても変わらない・試した回数に数えない）。"""
    from noesis import settings

    if settings.load()["llm"]["paused"]:
        raise LlmNotAllowed("AI を使う作業をまとめて止めています（設定 → AI）")


async def complete(model: str, messages: list[dict], *, max_tokens: int = 2048, temperature: float = 0.3, purpose: str = "prep", abandon=None, response_format: dict | None = None) -> str:
    """1 回の生成。混み合いなら RETRY_DELAYS の間隔で待ってやり直す（最大 3 回）。鍵が無ければ LlmNotAllowed、1 日の上限なら LlmDailyLimit、それ以外の失敗は LlmUnavailable。"""
    if purpose not in PURPOSES:
        raise ValueError("purpose が違います")
    _refuse_vault(messages)
    await asyncio.to_thread(_refuse_paused)
    cfg = await asyncio.to_thread(_cfg)
    for delay in (*RETRY_DELAYS, None):
        try:
            return await _complete_once(model, messages, max_tokens=max_tokens, temperature=temperature, purpose=purpose, cfg=cfg, response_format=response_format)
        except LlmDailyLimit:
            raise
        except LlmUnavailable as exc:
            if delay is None or not is_busy(str(exc)) or (abandon is not None and abandon()):      # 待っている間にモデルが切り替わったら、待たずに呼び出し側へ返す
                await asyncio.to_thread(_record_failure, str(exc))
                raise
            logger.info("LLM が混み合っているので %d 秒後にやり直します（%s）: %s", int(delay), model, exc)
            await _sleep(delay)
    raise LlmUnavailable("LLM が混み合っていました")   # ここには来ない


def _chain_fail(model: str, reason: str) -> None:
    from noesis import llm_models

    llm_models.record(model, False, reason)
    if is_gateway(model) and (reason == "通信の失敗" or reason.startswith("HTTP 5") or reason in ("HTTP 401", "HTTP 403")):      # つながらない（電源が切れている・時間切れ・5xx）・断られた（メインの Noesis でない・切にされている）→ しばらく順番から外す
        llm_models.gateway_down(reason)


async def _post(body: dict, key: str) -> tuple[int, str]:
    """OpenRouter へ 1 回 POST（試験が差し替える）。(HTTP の状態, 本文)。鍵はここだけで使う。"""
    _refuse_vault(body)
    import httpx

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": net.UA,
               "X-Title": "Noesis"}
    try:
        async with egress.guarded_client(timeout=TIMEOUT_SECONDS) as client:
            resp = await client.post(ENDPOINT, json=body, headers=headers)
            return resp.status_code, resp.text[:200_000]
    except egress.EgressRejected as exc:
        raise LlmUnavailable(f"接続しませんでした: {exc}") from exc
    except httpx.TimeoutException as exc:
        raise LlmUnavailable("OpenRouter が時間内に応答しませんでした") from exc
    except httpx.HTTPError as exc:
        raise LlmUnavailable(f"OpenRouter に接続できません: {type(exc).__name__}") from exc


def _error_message(status: int, text: str) -> str:
    try:
        body = json.loads(text)
        detail = body.get("error") or body.get("detail") or {}      # AONEXIS のゲートウェイは {"detail": "理由"} で断る
        reason = detail.get("message") if isinstance(detail, dict) else str(detail)
    except (ValueError, AttributeError):
        reason = ""
    reason = re.sub(r"sk-[A-Za-z0-9_-]{6,}", "[鍵]", str(reason or ""))[:150]
    return f"HTTP {status}" + (f": {reason}" if reason else "")


def _content_from(model: str, text: str) -> str:
    """OpenAI 互換の答え（choices[0].message.content）を取り出す。形が違う・空なら LlmUnavailable。"""
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("error") and not data.get("choices"):      # 200 のまま混み合いを返すことがある
            err = data["error"] if isinstance(data["error"], dict) else {}
            _chain_fail(model, "答えの中の混み合い")
            raise LlmUnavailable(_error_message(int(err.get("code") or 502) if str(err.get("code") or "").isdigit() else 502, text))
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LlmUnavailable("OpenRouter の答えの形が違います" if not is_gateway(model) else "ゲートウェイの答えの形が違います") from exc
    if not isinstance(content, str) or not content.strip():
        _chain_fail(model, "空の答え")
        raise LlmUnavailable("LLM の答えが空でした")
    return content


# 構造化出力（response_format）を受け付けなかったモデル（HTTP 400・422）。以後は付けずに呼ぶ（プロセスの間だけ覚える）
_NO_SCHEMA: set[str] = set()


def _schema_refused(model: str, status: int, response_format: dict | None) -> bool:
    """構造化出力つきの呼び出しが 400・422 で断られたか（断られたら覚えて、呼び出し側が付けずにやり直す）。"""
    if response_format is not None and status in (400, 422):
        _NO_SCHEMA.add(model)
        return True
    return False


async def _complete_once(model: str, messages: list[dict], *, max_tokens: int, temperature: float, purpose: str, cfg: dict, response_format: dict | None = None) -> str:
    if model in _NO_SCHEMA:
        response_format = None
    if is_gateway(model):
        return await _complete_gateway(model, messages, max_tokens=max_tokens, temperature=temperature, gw=cfg["gateway"], response_format=response_format)
    try:
        key = await asyncio.to_thread(secretbox.get_secret, KEY_NAME)
    except secretbox.SecretError as exc:
        raise LlmNotAllowed(str(exc)) from exc
    if not key:
        raise LlmNotAllowed("OpenRouter の鍵が未設定です（設定で入れてください）")
    await _reserve(purpose, cfg)
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature, "reasoning": {"enabled": False}}
    if response_format is not None:
        body["response_format"] = response_format
    started = _clock()
    try:
        status, text = await _post(body, key)
    except LlmUnavailable:
        note_model(model, ok=False, ms=int((_clock() - started) * 1000))
        _chain_fail(model, "通信の失敗")
        raise
    if status >= 400 and _schema_refused(model, status, response_format):
        return await _complete_once(model, messages, max_tokens=max_tokens, temperature=temperature, purpose=purpose, cfg=cfg)
    if status >= 400:
        note_model(model, ok=False, status=status, ms=int((_clock() - started) * 1000))
        _chain_fail(model, "429" if status == 429 else f"HTTP {status}")
        raise LlmUnavailable(_error_message(status, text))
    note_model(model, ok=True, status=status, ms=int((_clock() - started) * 1000))
    note_finish(model, text)
    return _content_from(model, text)


# ---- 評価の入口（hub.sh の llm-try・numeric-try） ----

TRIAL_MAX_CALLS = 400      # 1 つのプロセスで評価の入口から送れる回数の上限（台帳には数えない代わりに、ここで止める）
_trial_calls = [0]


async def trial_complete(provider: str, model: str, messages: list[dict], *, key: str, base_url: str = "", max_tokens: int = 6000,
                         temperature: float = 0.2, timeout: float = 300, response_format: dict | None = None) -> str:
    """評価用の 1 回の呼び出し。返すのは**生の応答の本文**（reply_text で答えを取り出す。再生のために保存できる）。
    LLM の呼び出しの入口は llm.py の中だけ（complete と、この関数。route_verify が、外から _post・_post_gateway を直に呼ぶのを落とす）。
    評価は 1 日の回数の台帳・用途の割り当てには数えない（何も書かない決まり）。代わりに、金庫の検査（_refuse_vault）と、
    プロセスごとの上限（TRIAL_MAX_CALLS）を通す。鍵は引数の値だけ（設定の鍵には触れない）。400 以上は LlmHttpError。"""
    if provider not in ("gateway", "openrouter"):
        raise ValueError("provider が違います")
    _refuse_vault(messages)
    if _trial_calls[0] >= TRIAL_MAX_CALLS:
        raise LlmQuotaLimit(f"評価の呼び出しの上限（{TRIAL_MAX_CALLS} 回）に達しました")
    _trial_calls[0] += 1
    body: dict = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if response_format is not None:
        body["response_format"] = response_format
    if provider == "gateway":
        status, text = await _post_gateway(base_url, body, key, timeout)
    else:
        body["reasoning"] = {"enabled": False}
        status, text = await _post(body, key)
    if status >= 400:
        raise LlmHttpError(_error_message(status, text), status)
    return text


def reply_text(provider: str, model: str, raw: str) -> str:
    """trial_complete が返した生の応答から、答えの本文を取り出す（形が違う・空なら LlmUnavailable）。"""
    return _content_from(f"{GATEWAY_PREFIX}{model}" if provider == "gateway" else model, raw)


# ---- ControlDeck のゲートウェイ（OpenAI 互換） ----

_gw_sems: dict[int, asyncio.Semaphore] = {}


def _gw_sem() -> asyncio.Semaphore:
    """同時 1 本（ControlDeck のチャット・開発を邪魔しない）。イベントループごとに 1 つ。"""
    loop = id(asyncio.get_running_loop())
    if loop not in _gw_sems:
        _gw_sems.clear()
        _gw_sems[loop] = asyncio.Semaphore(1)
    return _gw_sems[loop]


async def _gw_reserve(per_minute: int) -> None:
    while True:
        with _lock:
            now = _clock()
            while _gw_recent and now - _gw_recent[0] >= 60:
                _gw_recent.popleft()
            if len(_gw_recent) < per_minute:
                _gw_recent.append(now)
                return
            wait = min(60 - (now - _gw_recent[0]) + 0.1, MAX_MINUTE_WAIT)
        await _sleep(wait)


def _count_gateway() -> None:
    with _lock:
        raw = _read()
        raw["gateway"] = int(raw.get("gateway", 0)) + 1
        _write(raw)


def _gw_headers(key: str) -> dict:
    headers = {"Content-Type": "application/json", "User-Agent": net.UA, PRIORITY_HEADER: "background", USAGE_HEADER: "noesis"}      # Noesis の要求はすべて後回し（ControlDeck の前景として数えない）
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


async def _post_gateway(base_url: str, body: dict, key: str, timeout: float) -> tuple[int, str]:
    """ゲートウェイへ 1 回 POST（試験が差し替える）。URL は設定の値だけ（LAN の私的な IP は許すが、メタデータ・リンクローカルは通さない。
    出口は egress.lan_client の関所。リダイレクトは追わない）。"""
    import httpx

    _refuse_vault(body)
    try:
        async with egress.lan_client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
            resp = await client.post(base_url.rstrip("/") + "/chat/completions", json=body, headers=_gw_headers(key))
            return resp.status_code, resp.text[:200_000]
    except egress.EgressRejected as exc:
        raise LlmUnavailable(f"接続しませんでした: {exc}") from exc
    except httpx.TimeoutException as exc:
        raise LlmUnavailable("ゲートウェイが時間内に応答しませんでした") from exc
    except httpx.HTTPError as exc:
        raise LlmUnavailable(f"ゲートウェイに接続できません: {type(exc).__name__}") from exc


async def get_gateway_models(base_url: str, key: str, timeout: float = 15.0) -> tuple[int, str]:
    """GET {base}/models（接続を試す・モデルの一覧。試験が差し替える）。出口は _post_gateway と同じ（egress.lan_client）。"""
    import httpx

    try:
        async with egress.lan_client(timeout=httpx.Timeout(timeout, connect=8.0)) as client:
            resp = await client.get(base_url.rstrip("/") + "/models", headers=_gw_headers(key))
            return resp.status_code, resp.text[:500_000]
    except egress.EgressRejected as exc:
        raise LlmUnavailable(f"接続しませんでした: {exc}") from exc
    except httpx.TimeoutException as exc:
        raise LlmUnavailable("ゲートウェイが時間内に応答しませんでした") from exc
    except httpx.HTTPError as exc:
        raise LlmUnavailable(f"ゲートウェイに接続できません: {type(exc).__name__}") from exc


async def _complete_gateway(model: str, messages: list[dict], *, max_tokens: int, temperature: float, gw: dict, response_format: dict | None = None) -> str:
    if not gw["base_url"]:      # 分析の経路は URL だけを要る（gateway.enabled はふだんの下ごしらえの順番の設定）
        raise LlmNotAllowed("ゲートウェイの URL が設定されていません")
    try:
        key = await asyncio.to_thread(secretbox.get_secret, GATEWAY_KEY_NAME) or ""
    except secretbox.SecretError as exc:
        raise LlmNotAllowed(str(exc)) from exc
    await _gw_reserve(gw["minute_limit"])
    body = {"model": model[len(GATEWAY_PREFIX):], "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if not gw.get("thinking", False):
        body.update(THINKING_OFF)
    if response_format is not None:
        body["response_format"] = response_format
    async with _gw_sem():
        started = _clock()
        try:
            status, text = await _post_gateway(gw["base_url"], body, key, gw["timeout_seconds"])
        except LlmUnavailable:
            note_model(model, ok=False, ms=int((_clock() - started) * 1000))
            _chain_fail(model, "通信の失敗")
            raise
    await asyncio.to_thread(_count_gateway)
    ms = int((_clock() - started) * 1000)
    if status >= 400 and _schema_refused(model, status, response_format):
        return await _complete_gateway(model, messages, max_tokens=max_tokens, temperature=temperature, gw=gw)
    if status >= 400:
        note_model(model, ok=False, status=status, ms=ms)
        _chain_fail(model, f"HTTP {status}")
        raise LlmUnavailable(_error_message(status, text).replace(key, "[鍵]") if key else _error_message(status, text))
    note_model(model, ok=True, status=status, ms=ms)
    note_finish(model, text)
    return _content_from(model, text)


# ---- 分析用の取り出しの入口（analysis.py が使う。同時数・前景への譲り方は analysis.py が持つ。ここは「1 回の送信」と状態の読みだけ） ----

async def _request_gateway(method: str, path: str, body: dict | None, key: str, timeout: float, base_url: str) -> tuple[int, str]:
    """ゲートウェイへ GET・POST を 1 回（試験が差し替える）。出口は _post_gateway と同じ egress.lan_client。URL は設定の値だけ。"""
    import httpx

    if body is not None:
        _refuse_vault(body)
    try:
        async with egress.lan_client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
            resp = await client.request(method, base_url.rstrip("/") + path, json=body, headers=_gw_headers(key))
            return resp.status_code, resp.text[:200_000]
    except egress.EgressRejected as exc:
        raise LlmUnavailable(f"接続しませんでした: {exc}") from exc
    except httpx.TimeoutException as exc:
        raise LlmUnavailable("ゲートウェイが時間内に応答しませんでした") from exc
    except httpx.HTTPError as exc:
        raise LlmUnavailable(f"ゲートウェイに接続できません: {type(exc).__name__}") from exc


async def _gateway_key() -> str:
    try:
        return await asyncio.to_thread(secretbox.get_secret, GATEWAY_KEY_NAME) or ""
    except secretbox.SecretError as exc:
        raise LlmNotAllowed(str(exc)) from exc


def _gateway_cfg() -> dict:
    gw = _cfg()["gateway"]
    if not gw["base_url"]:      # 分析の経路は URL だけを要る（gateway.enabled はふだんの下ごしらえの順番の設定）
        raise LlmNotAllowed("ゲートウェイの URL が設定されていません")
    return gw


async def gateway_status() -> dict | None:
    """GET {ゲートウェイ}/status（ControlDeck の口: active_requests・background_requests・last_foreground_at・loaded・now）。
    404 など使えないとき・形が違うときは None（呼び出し側は安全側＝走らない・譲る）。"""
    try:
        gw = _gateway_cfg()
        status, text = await _request_gateway("GET", "/status", None, await _gateway_key(), 15.0, gw["base_url"])
    except (LlmNotAllowed, LlmUnavailable):
        return None
    if status != 200:
        return None
    try:
        data = json.loads(text)
        loaded = data["loaded"]
        out = {"active_requests": int(data["active_requests"]), "background_requests": int(data.get("background_requests") or 0), "loaded": [str(m) for m in loaded],
               "last_foreground_at": None if data.get("last_foreground_at") is None else float(data["last_foreground_at"]), "now": float(data["now"])}
    except (ValueError, KeyError, TypeError):
        return None
    return out


async def gateway_load(model: str) -> bool:
    """POST {ゲートウェイ}/models/{model}/load（載るまで待って {"ready": true}）。載ったら True。"""
    from urllib.parse import quote

    try:
        gw = _gateway_cfg()
        status, text = await _request_gateway("POST", f"/models/{quote(model, safe='')}/load", {}, await _gateway_key(), float(max(gw["timeout_seconds"], 600)), gw["base_url"])
    except (LlmNotAllowed, LlmUnavailable) as exc:
        logger.info("モデルを載せられませんでした: %s", exc)
        return False
    if status >= 400:
        return False
    try:
        return bool(json.loads(text).get("ready"))
    except (ValueError, AttributeError):
        return False


async def analysis_complete(model: str, messages: list[dict], *, max_tokens: int, thinking: bool = False, temperature: float = 0.2) -> str:
    """分析用の 1 回の生成（ゲートウェイの model へ。名前は "gateway:" なしの素の名前）。1 分の上限・同時 1 本・OpenRouter の台帳には掛けない
    （同時数は analysis.py の parallel で抑え、要求には X-LLM-Priority: background が付くので ControlDeck の前景を数えない）。
    thinking が偽なら思考を切る本文を足す。失敗は LlmUnavailable・使えなければ LlmNotAllowed。呼び出しの入口は complete・trial_complete・この関数だけ。"""
    _refuse_vault(messages)
    await asyncio.to_thread(_refuse_paused)
    gw = _gateway_cfg()
    key = await _gateway_key()
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if not thinking:
        body.update(THINKING_OFF)
    name = f"{GATEWAY_PREFIX}{model}"
    started = _clock()
    try:
        status, text = await _post_gateway(gw["base_url"], body, key, gw["timeout_seconds"])
    except LlmUnavailable:
        note_model(name, ok=False, ms=int((_clock() - started) * 1000))
        raise
    await asyncio.to_thread(_count_gateway)
    ms = int((_clock() - started) * 1000)
    if status >= 400:
        note_model(name, ok=False, status=status, ms=ms)
        raise LlmUnavailable(_error_message(status, text).replace(key, "[鍵]") if key else _error_message(status, text))
    note_model(name, ok=True, status=status, ms=ms)
    note_finish(name, text)
    return _content_from(name, text)
