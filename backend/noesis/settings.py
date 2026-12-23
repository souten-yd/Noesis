"""ニュースの「更新・LLM・RAG」の設定（全体で 1 つ。data_dir/news/settings.json）。

2026-11-23 利用者「ニュースページ及びフィードの更新タイミング、その際に利用する LLM は個別に設定できること。このデータは基本公開情報だと思うので
OpenRouter の無料 LLM の利用を想定している。もちろんローカル LLM でも良い。検索した情報については、RAG に蓄積し…」。

- 更新: ホームのフィードの読み直しの間隔・日刊のまとめの時刻・週刊のまとめの曜日と時刻・取得しない時間帯。
  ニュースのページの取得の間隔（分）は従来どおり channels.json の interval_minutes（設定の「アーカイブ」）。
- LLM: 用途ごと（まとめ・一言要約と話題の語・記事の下ごしらえ〔概要・画像の描写・話題の語を 20 件ずつ 1 回で〕）に OpenRouter のモデルを選ぶ。
  まとめの重点（digest_focus）は利用者が書く自由記述。1 日・1 分の回数の上限（daily_limit・minute_limit）。
形は厳密に検査し、足りない項目は既定で補う。
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta

from noesis import filecache, writer
from noesis.config import data_dir
from noesis.llm import DEFAULT_DAILY_LIMIT, DEFAULT_MINUTE_LIMIT, DEFAULT_MODEL, DEFAULT_ANALYSIS, DEFAULT_GATEWAY, DEFAULT_NIGHT_FROM, DEFAULT_QUOTA, QUOTA_LABELS, default_quota
from noesis.sources import ConfigError

WEEKDAYS = ("月", "火", "水", "木", "金", "土", "日")     # 0 = 月曜（datetime.weekday と同じ）
FEED_MIN, FEED_MAX = 1, 240
ON_PRUNE = ("keep", "delete")
# まとめ書きの間隔（分）は選ぶ。QNAP の SSD・HDD への書き込みを減らすため既定は 1 時間（2026-11-30 利用者）。選択肢にない値（古い設定）は近い選択肢へ寄せる
FLUSH_CHOICES = (5, 15, 30, 60, 180, 360, 720, 1440)
FLUSH_DEFAULT = 60

FOCUS_MAX = 1000       # まとめの重点（自由記述）の上限の文字数
# 地図の上限の既定と天井。既定は ./hub.sh map-bench の実測（サーバー 1 秒・描画 2 秒・操作 30fps に収まる最大）から決めた。天井は SQLite・応答の大きさの実測の限界の少し手前
MAP_LIMIT_DEFAULT = {"nodes": 10_000, "edges": 30_000, "isolated": 500, "community_nodes": 2000, "community_edges": 10_000}
MAP_LIMIT_CEIL = {"nodes": 100_000, "edges": 300_000, "isolated": 20_000, "community_nodes": 100_000, "community_edges": 300_000}
MAP_LIMIT_FLOOR = {"nodes": 10, "edges": 10, "isolated": 0, "community_nodes": 1, "community_edges": 1}
MAP_LIMIT_LABEL = {"nodes": "全体の地図の点", "edges": "全体の地図の線", "isolated": "全体の地図の孤立した点", "community_nodes": "まとまりの中の点", "community_edges": "まとまりの中の線"}
DEFAULTS: dict = {
    "feed_refresh_minutes": 15,
    "digest_daily": {"enabled": True, "time": "06:30"},
    "digest_weekly": {"enabled": True, "weekday": 0, "time": "07:00"},
    "quiet": {"enabled": False, "start": "01:00", "end": "05:00"},
    # お休みモード（rest.py）。既定は切。休止中の動き: keep_memory / stop_all / flush_at_limit
    "rest": {"enabled": False, "start": "01:00", "end": "06:00", "mode": "keep_memory"},
    # 保存とログ（Write Coordinator・writer.py）。log_file・access_log は再起動で効く
    "storage": {"flush_minutes": FLUSH_DEFAULT, "max_items": 1000, "max_mb": 128, "log_file": False, "access_log": False, "compress_years": 1, "import_max_mb": 2048,
                "retention": {"enabled": True, "max_gb": 20, "tier_days": [90, 365, 1095], "focus_categories": [], "focus_channels": [], "fetch_log_days": 30}},
    # 本文の取り出し（bodies.py）: 重要度の高い記事から、1 日 per_day 件・1 分 per_minute 件まで
    "body": {"enabled": True, "per_day": 2000, "per_minute": 6, "analysis_wait_hours": 6},
    # 軽い翻訳（translate.py）。engine は quickmt（英→日・CTranslate2・int8）か off。モデルは利用者の操作で取得する（設定の「翻訳」の節）。
    # body_per_day は空いている時間にまとめて訳す本文の 1 日の件数の上限（残りは記事を開いたときに要求する）。glossary は対訳表（英語→日本語）、keep は訳さずそのまま残す語
    "translate": {"engine": "quickmt", "threads": 2, "batch": 32, "beam": 2, "cpu_isa": "", "body_enabled": True, "body_per_day": 100, "body_max_chars": 20000,
                  "ondemand": True, "hq_jobs": True, "llm_wait_hours": 6, "glossary": {}, "keep": [], "max_en_ratio": 0.5},
    # ControlDeck とのつなぎ（link.py）。allow_confidential は **つなぐとき** に読む: true でつなぐと、そのトークンは機密（confidential）の区分も読める
    # （要求のたびに confidential=true を付けたときだけ）。既定は false＝公開（public）だけ。つないだあとに変えても、つないだ相手は変わらない（つなぎ直す）
    "link": {"allow_confidential": False, "allow_vault": False},
    # 負荷の計測（loadlog.py）。1 分ごと・keep_days 日・max_mb を超えたら古い方から消す
    "load": {"enabled": True, "keep_days": 30, "max_mb": 64},
    # 相手の Noesis（primary）を追う側（follower。peer.py）の設定。つなぐ・止めるは画面の操作（鍵・相手の URL は peer の状態に別に持つ）。
    # stop_own_fetch: つないでいる間は自分の取得（ニュース・connector）を止める。shards: 写す知識の分野（空なら写さない）。金庫の分野は相手が許したときだけ来る
    "peer": {"stop_own_fetch": True, "interval_minutes": 15, "sync_news": True, "sync_things": True, "sync_load": True, "shards": [], "sync_all_shards": True},
    # 知識の地図の「重力」（mapgrav.py）。点の大きさ＝重要度の混ぜ方（検索で当たった回数・カードを開いた回数・直近の記事での出現・関係の中心性）と、数える日数
    # limits は全体の地図・まとまりの地図の点・線の数の上限（things.map_limits。天井は MAP_LIMIT_CEIL。既定の決め方は docs/ARCHITECTURE.md「地図の上限」と ./hub.sh map-bench）
    "map": {"window_days": 30, "weights": {"search": 0.25, "card": 0.15, "recent": 0.35, "centrality": 0.25}, "limits": dict(MAP_LIMIT_DEFAULT)},
    # 測定の記録（measure_job.py・measure_store.py。MEASUREMENT.md）。extract_enabled: 規則の取り出し（LLM なし）を取り込みの後に流す。
    # read_compare: 条件つきの比較（/metrics/compare）が読む元、read_entity: 物のカード・変化と矛盾（kg.history）が読む元。どちらも claims（今まで）か measurements（測定の表。
    # 取り出しが済んだ文書は measurements を読み、その文書の claims は読まない）。物への結び付けが基準を満たすまで read_entity は claims のまま
    "measure": {"extract_enabled": True, "read_compare": "claims", "read_entity": "claims"},
    # モデルは OpenRouter のモデル名（無料は :free で終わる）。下ごしらえは 20 件ずつ・1 日 daily_limit 回・1 分 minute_limit 回まで（llm.py）
    "llm": {"digest_model": DEFAULT_MODEL, "gist_enabled": False, "gist_model": DEFAULT_MODEL, "digest_focus": "", "paused": False, "prep_enabled": True,
            "prep_model": DEFAULT_MODEL, "prep_max_per_run": 100, "daily_limit": DEFAULT_DAILY_LIMIT, "minute_limit": DEFAULT_MINUTE_LIMIT,
            # 要素の取り出し（下ごしらえと同じ 1 回の呼び出しで）・次のモデル（1 番目は prep_model。空でよい）・用途ごとの割り当て・夜の後回しの仕事
            "resolve_enabled": True, "extract_enabled": True, "numeric_enabled": True, "fallback_models": [], "quota": dict(DEFAULT_QUOTA), "night_from": DEFAULT_NIGHT_FROM, "backfill_enabled": True,
            "gateway": dict(DEFAULT_GATEWAY), "analysis": dict(DEFAULT_ANALYSIS)},
}
_CLOCK = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
_lock = threading.Lock()


def _path():
    return data_dir() / "news" / "settings.json"


def _clock(value: object, label: str) -> str:
    text = str(value or "")
    if not _CLOCK.match(text):
        raise ConfigError(f"{label}は HH:MM の形です")
    return text


def _names(raw: object, label: str) -> list[str]:
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise ConfigError(f"{label}は文字の一覧です")
    return list(dict.fromkeys(x.strip()[:80] for x in raw if x.strip()))[:200]


def _retention(raw: dict) -> dict:
    """ニュースの保持の決まり（retention.py）。段の境目の日数は 3 つ（昇順）。max_gb は DB の使用量の上限（0 は容量では縮めない）。"""
    days = raw.get("tier_days", [90, 365, 1095])
    if not isinstance(days, list) or len(days) != 3:
        raise ConfigError("保持の段の境目は 3 つの日数です")
    days = [_int(d, "保持の段の境目（日）", 7, 36500) for d in days]
    if days != sorted(set(days)):
        raise ConfigError("保持の段の境目は昇順にしてください")
    return {"enabled": _bool(raw, "enabled", True), "max_gb": _int(raw.get("max_gb", 20), "ニュースの DB の容量の上限（GB。0 は上限なし）", 0, 100000),
            "tier_days": days, "focus_categories": _names(raw.get("focus_categories", []), "重点分野の情報源の分類"),
            "focus_channels": _names(raw.get("focus_channels", []), "重点分野のチャンネル"),
            "fetch_log_days": _int(raw.get("fetch_log_days", 30), "取得の記録を残す日数", 1, 3650)}


def _table(raw: dict, key: str) -> dict:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{key} は表です")
    return value


def _bool(table: dict, key: str, default: bool) -> bool:
    return bool(table[key]) if key in table else default


def _int(value: object, label: str, low: int, high: int) -> int:
    try:
        number = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        raise ConfigError(f"{label}は整数です") from None
    if not low <= number <= high:
        raise ConfigError(f"{label}は {low}〜{high} です")
    return number


def _flush_choice(minutes: int) -> int:
    """選択肢の中でいちばん近いもの（同じ近さなら長い方。書き込みを減らす側）。"""
    return min(FLUSH_CHOICES, key=lambda c: (abs(c - minutes), -c))


def _model(value: object, label: str) -> str:
    text = str(value or "").strip()
    if not _MODEL.match(text):
        raise ConfigError(f"{label}のモデル名の形が違います")
    return text


def _models(value: object) -> list[str]:
    """次のモデルの並び（最大 4 つ。空の欄は捨て、重複は 1 つにする）。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError("次のモデルは一覧です")
    out: list[str] = []
    for item in value:
        if str(item or "").strip():
            name = _model(item, "次のモデル")
            if name not in out:
                out.append(name)
    if len(out) > 4:
        raise ConfigError("次のモデルは 4 つまでです")
    return out


def _quota(value: object, daily: int) -> dict:
    """用途ごとの 1 日の割り当て。合計が 1 日の上限を超えたら断る（黙って縮めない）。無ければ既定の割合を上限に合わせる。"""
    if value is None:
        return default_quota(daily)
    if not isinstance(value, dict):
        raise ConfigError("用途ごとの割り当ては表です")
    given = dict(value)
    if "event" not in given:      # event を足す前の設定: 合計が上限に収まる範囲だけ足す（足りなければ 0。割り当てが 0 の用途も予備から借りて動く）
        given["event"] = max(0, min(DEFAULT_QUOTA["event"], daily - sum(_int(v, "割り当て", 0, 5000) for k, v in given.items() if k in DEFAULT_QUOTA)))
    if "resolve" not in given:      # resolve（名寄せの判定）を足す前の設定: 同じく、合計が上限に収まる範囲だけ足す
        given["resolve"] = max(0, min(DEFAULT_QUOTA["resolve"], daily - sum(_int(v, "割り当て", 0, 5000) for k, v in given.items() if k in DEFAULT_QUOTA)))
    out = {k: _int(given.get(k, DEFAULT_QUOTA[k]), f"{QUOTA_LABELS[k]}の割り当て", 0, 5000) for k in DEFAULT_QUOTA}
    if sum(out.values()) > daily:
        raise ConfigError(f"用途ごとの割り当ての合計（{sum(out.values())} 回）が 1 日の上限（{daily} 回）を超えています")
    return out


def gateway_url(value: object) -> str:
    """ControlDeck のゲートウェイの基準の URL（例 http://（ControlDeck の PC）:8765/api/v1/llm/v1）。http・https だけ・利用者の入力どおり（LAN の私的な IP も許す）。
    ユーザー名・パスワード・問い合わせ・# は断る。空は「未設定」。ニュースの取得の SSRF の守り（egress）とは別の道で、設定の値だけを使う。"""
    from urllib.parse import urlsplit

    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > 300 or re.search(r"\s", text):
        raise ConfigError("ゲートウェイの URL の形が違います")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ConfigError("ゲートウェイの URL の形が違います") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("ゲートウェイの URL は http:// か https:// で始めてください")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("ゲートウェイの URL に、ユーザー名・パスワード・問い合わせ・# は入れられません（鍵は別の欄に入れます）")
    return text.rstrip("/") if port is None or 1 <= port <= 65535 else ""


def _gateway(value: object) -> dict:
    if value is None:
        return dict(DEFAULT_GATEWAY)
    if not isinstance(value, dict):
        raise ConfigError("ゲートウェイの設定は表です")
    d = DEFAULT_GATEWAY
    out = {"enabled": _bool(value, "enabled", d["enabled"]), "base_url": gateway_url(value.get("base_url", "")),
           "model": _model(value.get("model", d["model"]), "ゲートウェイ"), "first": _bool(value, "first", d["first"]), "only": _bool(value, "only", d["only"]),
           "batch": _int(value.get("batch", d["batch"]), "ゲートウェイの 1 回の件数", 1, 30),
           "timeout_seconds": _int(value.get("timeout_seconds", d["timeout_seconds"]), "ゲートウェイの時間切れ（秒）", 30, 1800),
           "minute_limit": _int(value.get("minute_limit", d["minute_limit"]), "ゲートウェイの 1 分の上限", 1, 60),
           "cooldown_minutes": _int(value.get("cooldown_minutes", d["cooldown_minutes"]), "つながらないときに飛ばす分", 1, 120),
           "thinking": _bool(value, "thinking", d["thinking"])}
    if out["enabled"] and not out["base_url"]:
        raise ConfigError("ゲートウェイを使うには URL を入れてください")
    return out


def _analysis(value: object) -> dict:
    """分析用の取り出し（analysis.py）の設定。ゲートウェイのモデルへ、取り出しだけを 2 記事・思考オフ・9 並列で流す（実測の採用値）。"""
    if value is None:
        return dict(DEFAULT_ANALYSIS)
    if not isinstance(value, dict):
        raise ConfigError("分析の設定は表です")
    d = DEFAULT_ANALYSIS
    return {"enabled": _bool(value, "enabled", d["enabled"]), "model": _model(value.get("model", d["model"]), "分析"),
            "batch": _int(value.get("batch", d["batch"]), "分析の 1 回の記事数", 1, 10), "parallel": _int(value.get("parallel", d["parallel"]), "分析の同時数", 1, 32),
            "thinking": _bool(value, "thinking", d["thinking"]), "idle_minutes": _int(value.get("idle_minutes", d["idle_minutes"]), "分析がモデルを載せ替える空きの分", 1, 1440),
            "swap_when_idle": _bool(value, "swap_when_idle", d["swap_when_idle"]), "max_per_run": _int(value.get("max_per_run", d["max_per_run"]), "分析の 1 回の記事数の上限", 1, 20000),
            "lead_chars": _int(value.get("lead_chars", d["lead_chars"]), "分析で送る本文の文字数", 400, 20000),
            "relation_pass": _bool(value, "relation_pass", d["relation_pass"]), "verify": _bool(value, "verify", d["verify"]), "verify_add": _bool(value, "verify_add", d["verify_add"])}


def _focus(value: object) -> str:
    """まとめの重点（利用者が日本語で書く自由記述）。改行は残し、制御文字は除く。上限を超えたら黙って切らずに断る。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ConfigError("まとめの重点は文字列です")
    text = "".join(ch for ch in value.replace("\r\n", "\n").replace("\r", "\n") if ch == "\n" or (ch >= " " and ch != "\x7f")).strip()
    if len(text) > FOCUS_MAX:
        raise ConfigError(f"まとめの重点は {FOCUS_MAX} 文字までです（いま {len(text)} 文字）")
    return text


TRANSLATE_ENGINES = ("quickmt", "off")
CPU_ISAS = ("", "GENERIC", "SSE4_2", "AVX", "AVX2", "AVX512", "NEON")
_TERM = re.compile(r"^[^\x00-\x1f]{1,60}$")


def _terms(value: object, label: str, limit: int = 200) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{label}は一覧です")
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            if not _TERM.match(text):
                raise ConfigError(f"{label}の語の形が違います")
            if text not in out:
                out.append(text)
    if len(out) > limit:
        raise ConfigError(f"{label}は {limit} 語までです")
    return out


def _glossary(value: object) -> dict[str, str]:
    """対訳表（英語 → 日本語）。キーは英語の語・句（大文字小文字を区別しない）、値は日本語。最大 300 組。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError("対訳表は表です")
    out: dict[str, str] = {}
    for key, val in value.items():
        k, v = str(key or "").strip(), str(val or "").strip()
        if not k and not v:
            continue
        if not _TERM.match(k) or not _TERM.match(v) or not k.isascii():
            raise ConfigError("対訳表の語の形が違います（左は英語、右は日本語。60 文字まで）")
        out[k.lower()] = v
    if len(out) > 300:
        raise ConfigError("対訳表は 300 組までです")
    return out


def _translate(tr: dict) -> dict:
    d = DEFAULTS["translate"]
    engine = str(tr.get("engine", d["engine"]))
    if engine not in TRANSLATE_ENGINES:
        raise ConfigError("翻訳のエンジンは quickmt か off です")
    isa = str(tr.get("cpu_isa", "") or "").upper()
    if isa not in CPU_ISAS:
        raise ConfigError("CPU の命令の指定が正しくありません（空・GENERIC・SSE4_2・AVX・AVX2・AVX512・NEON）")
    ratio = tr.get("max_en_ratio", d["max_en_ratio"])
    try:
        ratio = float(ratio)
    except (TypeError, ValueError):
        raise ConfigError("英語のまま残る割合の上限は数です") from None
    if not 0.1 <= ratio <= 1.0:
        raise ConfigError("英語のまま残る割合の上限は 0.1〜1.0 です")
    return {"engine": engine, "threads": _int(tr.get("threads", d["threads"]), "翻訳のスレッド数", 1, 16), "batch": _int(tr.get("batch", d["batch"]), "翻訳のバッチ", 1, 128),
            "beam": _int(tr.get("beam", d["beam"]), "翻訳の beam", 1, 8), "cpu_isa": isa, "body_enabled": _bool(tr, "body_enabled", True),
            "body_per_day": _int(tr.get("body_per_day", d["body_per_day"]), "本文の翻訳の 1 日の件数", 0, 5000),
            "body_max_chars": _int(tr.get("body_max_chars", d["body_max_chars"]), "本文の翻訳の最大の文字数", 1000, 60000),
            "ondemand": _bool(tr, "ondemand", True), "hq_jobs": _bool(tr, "hq_jobs", True),
            "llm_wait_hours": _int(tr.get("llm_wait_hours", d["llm_wait_hours"]), "LLM を待つ時間", 1, 168),
            "glossary": _glossary(tr.get("glossary")), "keep": _terms(tr.get("keep"), "そのまま残す語"), "max_en_ratio": ratio}


def _float01(v: object, label: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ConfigError(f"{label}は数です") from None
    if not 0.0 <= x <= 1.0:
        raise ConfigError(f"{label}は 0〜1 です")
    return x


def normalize(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("設定の形が違います")
    out = json.loads(json.dumps(DEFAULTS))
    if "feed_refresh_minutes" in raw:
        try:
            minutes = int(raw["feed_refresh_minutes"])
        except (TypeError, ValueError):
            raise ConfigError("フィードの更新の間隔は整数（分）です") from None
        if not FEED_MIN <= minutes <= FEED_MAX:
            raise ConfigError(f"フィードの更新の間隔は {FEED_MIN}〜{FEED_MAX} 分です")
        out["feed_refresh_minutes"] = minutes
    daily = _table(raw, "digest_daily")
    out["digest_daily"] = {"enabled": _bool(daily, "enabled", True), "time": _clock(daily.get("time", "06:30"), "日刊の時刻")}
    weekly = _table(raw, "digest_weekly")
    try:
        weekday = int(weekly.get("weekday", 0))
    except (TypeError, ValueError):
        raise ConfigError("週刊の曜日は 0（月）〜6（日）です") from None
    if not 0 <= weekday <= 6:
        raise ConfigError("週刊の曜日は 0（月）〜6（日）です")
    out["digest_weekly"] = {"enabled": _bool(weekly, "enabled", True), "weekday": weekday, "time": _clock(weekly.get("time", "07:00"), "週刊の時刻")}
    quiet = _table(raw, "quiet")
    start, end = _clock(quiet.get("start", "01:00"), "取得しない時間帯の開始"), _clock(quiet.get("end", "05:00"), "取得しない時間帯の終わり")
    out["quiet"] = {"enabled": _bool(quiet, "enabled", False), "start": start, "end": end}
    rest_in = _table(raw, "rest")
    mode = str(rest_in.get("mode", "keep_memory"))
    if mode not in ("keep_memory", "stop_all", "flush_at_limit"):
        raise ConfigError("お休みモードの動きは keep_memory・stop_all・flush_at_limit のどれかです")
    out["rest"] = {"enabled": _bool(rest_in, "enabled", False), "start": _clock(rest_in.get("start", "01:00"), "お休みの開始"),
                   "end": _clock(rest_in.get("end", "06:00"), "お休みの終わり"), "mode": mode}
    st = _table(raw, "storage")
    out["storage"] = {"flush_minutes": _flush_choice(_int(st.get("flush_minutes", FLUSH_DEFAULT), "まとめ書きの間隔（分）", 1, 1440)),
                      "max_items": _int(st.get("max_items", 1000), "まとめ書きの件数の上限", 10, 100000),
                      "max_mb": _int(st.get("max_mb", 128), "まとめ書きの容量の上限（MB）", 1, 2048),
                      "log_file": _bool(st, "log_file", False), "access_log": _bool(st, "access_log", False),
                      "compress_years": _int(st.get("compress_years", 1), "古い記事の抜粋を圧縮する年数（0 は圧縮しない）", 0, 30),
                      "import_max_mb": _int(st.get("import_max_mb", 2048), "データの取り込みの大きさの上限（MB）", 16, 1048576),
                      "retention": _retention(_table(st, "retention"))}
    body = _table(raw, "body")
    out["body"] = {"enabled": _bool(body, "enabled", True), "per_day": _int(body.get("per_day", 2000), "本文の取り出しの 1 日の件数", 0, 5000),
                   "per_minute": _int(body.get("per_minute", 6), "本文の取り出しの 1 分の件数", 1, 60),
                   "analysis_wait_hours": _int(body.get("analysis_wait_hours", 6), "分析が本文を待つ時間（時間）", 0, 72)}
    out["translate"] = _translate(_table(raw, "translate"))
    mp = _table(raw, "map")
    mw = _table(mp, "weights")
    ml = _table(mp, "limits")
    out["map"] = {"window_days": _int(mp.get("window_days", 30), "地図の重要度を数える日数", 1, 365),
                  "weights": {k: _float01(mw.get(k, d), f"地図の重み（{k}）") for k, d in DEFAULTS["map"]["weights"].items()},
                  "limits": {k: _int(ml.get(k, d), f"{MAP_LIMIT_LABEL[k]}の上限", MAP_LIMIT_FLOOR[k], MAP_LIMIT_CEIL[k]) for k, d in MAP_LIMIT_DEFAULT.items()}}
    lk = _table(raw, "link")
    out["link"] = {"allow_confidential": _bool(lk, "allow_confidential", False), "allow_vault": _bool(lk, "allow_vault", False)}
    ld = _table(raw, "load")
    out["load"] = {"enabled": _bool(ld, "enabled", True), "keep_days": _int(ld.get("keep_days", 30), "負荷の記録を残す日数", 1, 365), "max_mb": _int(ld.get("max_mb", 64), "負荷の記録の大きさの上限（MB）", 1, 1024)}
    pr = _table(raw, "peer")
    shards = pr.get("shards", [])
    if not isinstance(shards, list) or len(shards) > 50 or not all(isinstance(x, str) and re.match(r"^[a-z][a-z0-9_]{1,30}$", x) for x in shards):
        raise ConfigError("写す知識の分野は分野の id の一覧です（50 まで）")
    out["peer"] = {"stop_own_fetch": _bool(pr, "stop_own_fetch", True), "interval_minutes": _int(pr.get("interval_minutes", 15), "相手との同期の間隔（分）", 1, 1440),
                   "sync_news": _bool(pr, "sync_news", True), "sync_things": _bool(pr, "sync_things", True), "sync_load": _bool(pr, "sync_load", True), "shards": list(dict.fromkeys(shards)),
                   "sync_all_shards": _bool(pr, "sync_all_shards", True)}
    ms = _table(raw, "measure")
    reads = {}
    for k, label in (("read_compare", "条件つきの比較"), ("read_entity", "物のカード・変化と矛盾")):
        reads[k] = str(ms.get(k, "claims"))
        if reads[k] not in ("claims", "measurements"):
            raise ConfigError(f"{label}の読む元は claims か measurements です")
    out["measure"] = {"extract_enabled": _bool(ms, "extract_enabled", True), **reads}
    llm = _table(raw, "llm")
    out["llm"] = {"digest_model": _model(llm.get("digest_model", DEFAULT_MODEL), "まとめ"), "gist_enabled": _bool(llm, "gist_enabled", False),
                  "gist_model": _model(llm.get("gist_model", DEFAULT_MODEL), "一言要約"), "digest_focus": _focus(llm.get("digest_focus", "")), "paused": _bool(llm, "paused", False),
                  "prep_enabled": _bool(llm, "prep_enabled", True), "resolve_enabled": _bool(llm, "resolve_enabled", True), "prep_model": _model(llm.get("prep_model", DEFAULT_MODEL), "下ごしらえ"),
                  "prep_max_per_run": _int(llm.get("prep_max_per_run", 100), "下ごしらえの 1 回の件数", 1, 200),
                  "daily_limit": _int(llm.get("daily_limit", DEFAULT_DAILY_LIMIT), "1 日の回数の上限", 1, 5000),
                  "minute_limit": _int(llm.get("minute_limit", DEFAULT_MINUTE_LIMIT), "1 分の回数の上限", 1, 100),
                  "extract_enabled": _bool(llm, "extract_enabled", True), "numeric_enabled": _bool(llm, "numeric_enabled", True), "fallback_models": _models(llm.get("fallback_models", [])),
                  "quota": _quota(llm.get("quota"), _int(llm.get("daily_limit", DEFAULT_DAILY_LIMIT), "1 日の回数の上限", 1, 5000)),
                  "night_from": _int(llm.get("night_from", DEFAULT_NIGHT_FROM), "夜の始まりの時", 0, 23), "backfill_enabled": _bool(llm, "backfill_enabled", True),
                  "gateway": _gateway(llm.get("gateway")), "analysis": _analysis(llm.get("analysis"))}
    return out


def load() -> dict:
    def build() -> dict:
        try:
            return normalize(json.loads(_path().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return normalize({})

    return filecache.get(_path(), build)      # type: ignore[return-value]  変わらないあいだはメモリから（読み込みの削減）


def save(raw: object) -> dict:
    cfg = normalize(raw)
    with _lock:
        writer.write_file(_path(), json.dumps(cfg, ensure_ascii=False, indent=1), name="settings.save")
    from noesis import rest

    rest.invalidate()
    return cfg


# ---- 時刻の判定 ----

def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def in_quiet(cfg: dict, now: datetime) -> bool:
    """取得しない時間帯の中か。開始は含み、終わりは含まない。開始 > 終了は日をまたぐ（22:00〜06:00）。"""
    quiet = cfg["quiet"]
    if not quiet["enabled"]:
        return False
    start, end, current = _minutes(quiet["start"]), _minutes(quiet["end"]), now.hour * 60 + now.minute
    if start == end:
        return False
    return start <= current < end if start < end else (current >= start or current < end)


def due_digests(cfg: dict, now: datetime) -> list[tuple[str, str]]:
    """いま作るべきまとめ [(period, day)]。直近の予定の時刻を過ぎていれば（寝ていた後でも）対象。作ったかの判定は呼ぶ側。
    日刊は今日の時刻、週刊は直近の（曜日, 時刻）。day はその予定の日付（YYYY-MM-DD）。"""
    out: list[tuple[str, str]] = []
    daily = cfg["digest_daily"]
    if daily["enabled"] and now.hour * 60 + now.minute >= _minutes(daily["time"]):
        out.append(("daily", now.strftime("%Y-%m-%d")))
    weekly = cfg["digest_weekly"]
    if weekly["enabled"]:
        day = now.date() - timedelta(days=(now.weekday() - weekly["weekday"]) % 7)
        if day == now.date() and now.hour * 60 + now.minute < _minutes(weekly["time"]):
            day -= timedelta(days=7)
        out.append(("weekly", day.isoformat()))
    return out
