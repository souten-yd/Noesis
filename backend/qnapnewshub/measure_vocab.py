"""測定の語彙（MEASUREMENT 2.3〜2.5）: 分野ごとの条件・指標・単位・名寄せの規則。

標準ライブラリだけ。bench を import しない（bench がこのモジュールへ委譲する）。
- DOMAINS: 分野ごとの条件の欄と型。書かれていない欄は行を作らない（疎）。
- COND_PATTERNS / condition_candidates_at: 文から拾える条件と原文の位置。
- METRIC_RULES / metric_id: 速度の指標の判定（複数の手がかりは不明）。
- UNIT_DIM / normalize_unit: 次元つきの単位。次元の違う量は比べない。
- ALIASES / normalize_condition: 明示の別名だけの完全一致（部分一致しない）。
- PRICE_PATTERNS: 価格の通貨・税の規則。その他の欄は定義だけで規則を作らない。
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

# 条件の値の最大長（bench.COND_MAX_CHARS と同じ値。委譲側から参照する）。
COND_MAX_CHARS = 60

DOMAINS: dict[str, dict[str, str]] = {
    "llm_perf": {
        "model": "名前", "model_params": "数＋単位", "quant": "語", "quant_variant": "語",
        "hw": "名前", "hw_count": "整数", "vram": "数＋単位", "cpu": "名前",
        "cpu_threads": "整数", "ram": "数＋単位", "mem_bw": "数＋単位", "engine": "語",
        "backend": "語", "engine_version": "語", "prompt_tokens": "整数", "gen_tokens": "整数",
        "ctx": "整数", "concurrency": "整数", "batch": "整数", "ubatch": "整数",
        "offload": "語・整数", "speculative": "語", "flash_attn": "真偽", "kv_type": "語",
        "power": "数＋単位", "power_limit": "数＋単位", "benchmark": "語",
    },
    "price": {
        "currency": "語", "region": "語", "edition": "語",
        "channel": "語", "tax": "語", "period": "語",
    },
}

# bench.cond_candidates が今と同じ候補を返すための規則（6 欄）。
# 括弧付きの欄は値を group から組み立てる（ctx: 数＋K/M、version: 小数の版または b1234）。
COND_PATTERNS: dict[str, re.Pattern[str]] = {
    "quant": re.compile(r"\b(?:(?:ud-)?i?q[2-8]_(?:k_)?(?:xxs|xs|s|m|l|0|1)|iq[1-4]_(?:xxs|xs|s|m|nl)|[fb]f?16|fp(?:4|8|16|32)|nvfp4|mxfp4|int[48]|[2-8][- ]?bit|q[2-8](?![_-]))\b|[2-8] ?ビット", re.I),
    "hw": re.compile(r"\b(?:(?:amd ?)?radeon ?(?:ai ?pro ?)?r9700|rtx ?(?:pro )?\d{4}(?: ?ti)?(?: ?super)?|gtx ?\d{3,4}|rx ?\d{4}(?: ?xt)?|r9700|mi\d{2,3}x?|[hab]\d{2,3}0?|gb\d{2,3}|m[1-9] ?(?:pro|max|ultra)?|a1[0-9] ?pro|snapdragon ?\w*(?: ?elite)?|"
                     r"arc ?[ab]\d{3}|radeon ?(?:pro )?\w+ ?\d*|strix ?halo|dgx ?spark|jetson ?\w+|ryzen ?ai ?\w*)\b|骁龙 ?\w+(?: ?elite)?|スナドラ ?\w*", re.I),
    "engine": re.compile(r"\b(?:llama\.cpp|vllm|sglang|ollama|mlx|tensorrt-?llm|onnx ?runtime|ctranslate2|lm studio|exllama\w*|transformers|openvino|candle|burn|mistral\.rs|strata|radiance)\b", re.I),
    "backend": re.compile(r"\b(?:rocm|cuda|vulkan|metal|migraphx|directml|hexagon|coreml|webgpu)\b", re.I),
    "ctx": re.compile(r"(?:\b(\d{1,4}(?:\.\d)?) ?([km]) ?(?:tokens? )?(?:ctx|context|コンテキスト)|(?:ctx|context(?: length| window)?|コンテキスト(?:長|窓|ウィンドウ)?|文脈(?:の)?長さ?)[ :=は]*(\d{1,4}(?:\.\d)?) ?([km])\b)", re.I),
    "version": re.compile(r"\bv?(\d+\.\d+(?:\.\d+){0,2})\b(?= ?(?:版|release|で|にて|時点|以降|以上))|\bb(\d{4,5})\b"),
}

# 速度の規則は今の bench.metric_id と同じ順・同じ判定（複数は不明、per-user/per-request は優先）。
# その他の欄は C2 の語彙の定義（既存の比較の答えを変えないため metric_id では速度にだけ使う）。
METRIC_RULES: dict[str, re.Pattern[str]] = {
    "llm.prefill_tps": re.compile(r"\bprefill\b|\bpp\d+\b|prompt processing|プリフィル|前処理|入力処理", re.I),
    "llm.decode_tps": re.compile(r"\bdecode\b|\btg\d+\b|generation speed|生成速度|デコード", re.I),
    "llm.throughput_total_tps": re.compile(r"aggregate|total throughput|合計スループット|総スループット|合計.*tok/s", re.I),
    "llm.throughput_per_user_tps": re.compile(r"\bper[- ]user\b|/\s*user\b|ユーザー(?:1人|一人)?あたり|1人当たり", re.I),
    "llm.throughput_per_request_tps": re.compile(r"\bper[- ]request\b|/\s*request\b|リクエスト(?:ごと|あたり)", re.I),
    "llm.tps_unspecified": re.compile(r"(?!)"),   # 手がかりが無い・競合するときの既定（上述のどれでもない）
    "llm.ttft_ms": re.compile(r"\bTTFT\b|time to first token|初回応答", re.I),
    "llm.tpot_ms": re.compile(r"\bTPOT\b|time per output token|トークンごとの時間", re.I),
    "llm.itl_ms": re.compile(r"\bITL\b|inter[- ]token latency|トークン間隔", re.I),
    "llm.score": re.compile(r"\bMMLU\b|\bSWE-bench\b|ベンチマーク(?:点|スコア)|スコア", re.I),
    "price.amount": re.compile(r"USD|JPY|EUR|GBP|\$|€|£|¥|円|ドル", re.I),
    "hw.memory_size": re.compile(r"\bVRAM\b|\bmemory\b|メモリ|容量", re.I),
}

# (次元, 基準の単位, 倍率)。通貨は換算しない（通貨ごとに次元を分ける）。
UNIT_DIM: dict[str, tuple[str, str, float]] = {
    "ns": ("time", "s", 1e-9), "µs": ("time", "s", 1e-6), "μs": ("time", "s", 1e-6),
    "us": ("time", "s", 1e-6), "ms": ("time", "s", 1e-3), "s": ("time", "s", 1.0),
    "秒": ("time", "s", 1.0), "min": ("time", "s", 60.0), "h": ("time", "s", 3600.0),
    "tok/s": ("speed", "tok/s", 1.0), "tokens/s": ("speed", "tok/s", 1.0),
    "token/s": ("speed", "tok/s", 1.0), "tok/sec": ("speed", "tok/s", 1.0),
    "tokens/sec": ("speed", "tok/s", 1.0), "tps": ("speed", "tok/s", 1.0),
    "tok/min": ("speed", "tok/s", 1 / 60), "tokens/min": ("speed", "tok/s", 1 / 60),
    "b": ("bytes", "B", 1.0), "kb": ("bytes", "B", 1e3), "mb": ("bytes", "B", 1e6),
    "gb": ("bytes", "B", 1e9), "tb": ("bytes", "B", 1e12),
    "kib": ("bytes", "B", 1024.0), "mib": ("bytes", "B", 1024.0 ** 2), "gib": ("bytes", "B", 1024.0 ** 3),
    "mw": ("power", "W", 1e-3), "w": ("power", "W", 1.0), "kw": ("power", "W", 1e3),
    "mhz": ("frequency", "Hz", 1e6), "ghz": ("frequency", "Hz", 1e9), "hz": ("frequency", "Hz", 1.0),
    "%": ("percent", "%", 1.0), "％": ("percent", "%", 1.0),
    "usd": ("money:USD", "USD", 1.0), "$": ("money:USD", "USD", 1.0), "ドル": ("money:USD", "USD", 1.0),
    "dollar": ("money:USD", "USD", 1.0), "dollars": ("money:USD", "USD", 1.0),
    "eur": ("money:EUR", "EUR", 1.0), "€": ("money:EUR", "EUR", 1.0), "ユーロ": ("money:EUR", "EUR", 1.0),
    "euro": ("money:EUR", "EUR", 1.0), "euros": ("money:EUR", "EUR", 1.0),
    "gbp": ("money:GBP", "GBP", 1.0), "£": ("money:GBP", "GBP", 1.0), "ポンド": ("money:GBP", "GBP", 1.0),
    "pound": ("money:GBP", "GBP", 1.0), "pounds": ("money:GBP", "GBP", 1.0),
    "jpy": ("money:JPY", "JPY", 1.0), "¥": ("money:JPY", "JPY", 1.0), "円": ("money:JPY", "JPY", 1.0),
    "yen": ("money:JPY", "JPY", 1.0), "日本円": ("money:JPY", "JPY", 1.0),
}

# 表示の単位（値の倍率は変えない）。記号・語・大小・全半角を寄せた鍵から引く。
UNIT_DISPLAY: dict[str, str] = {
    "b": "B", "kb": "KB", "mb": "MB", "gb": "GB", "tb": "TB",
    "kib": "KiB", "mib": "MiB", "gib": "GiB",
    "ns": "ns", "µs": "μs", "μs": "μs", "us": "μs", "ms": "ms", "s": "s", "秒": "秒",
    "min": "min", "h": "h",
    "mw": "mW", "w": "W", "kw": "kW",
    "mhz": "MHz", "ghz": "GHz", "hz": "Hz",
    "%": "%", "％": "%",
    "tok/min": "tok/min", "tokens/min": "tok/min",
}

# 時間の単位の語を記号へ寄せる（秒の仲間だけ。種類が限られるので表で持つ）。
_TIME_UNIT_WORDS: dict[str, str] = {
    "sec": "s", "secs": "s", "second": "s", "seconds": "s",
    "msec": "ms", "msecs": "ms", "millisecond": "ms", "milliseconds": "ms",
    "usec": "us", "usecs": "us", "microsecond": "us", "microseconds": "us",
    "nsec": "ns", "nsecs": "ns", "nanosecond": "ns", "nanoseconds": "ns",
    "minute": "min", "minutes": "min", "mins": "min",
    "hour": "h", "hours": "h", "hr": "h", "hrs": "h",
}

# 明示の別名だけ。辞書に無い値は表記の正規化だけして完全一致（部分一致しない）。
ALIASES: dict[str, dict[str, str]] = {
    "hw": {"amdradeonr9700": "r9700", "radeonr9700": "r9700",
           "amdradeonaipror9700": "r9700", "radeonaipror9700": "r9700"},
    "quant": {}, "engine": {}, "backend": {},
}

# region / edition / channel / period は DOMAINS に定義だけ置き、規則は作らない。
PRICE_PATTERNS: dict[str, re.Pattern[str]] = {
    "currency": re.compile(r"(?<![A-Za-z])(?:USD|EUR|GBP|JPY|\$|€|£|¥|円)(?![A-Za-z])", re.I),
    "tax": re.compile(r"税込(?:み|価格)?|税抜(?:き)?|税別|税なし|tax\s*(?:included|incl\.?|excluded|excl\.?|free)|before\s+tax|after\s+tax", re.I),
}


def fold(value: object) -> str:
    """NFKC・小文字・空白/ハイフン/下線を除いた照合用の鍵。"""
    return re.sub(r"[\s_\-]+", "", unicodedata.normalize("NFKC", str(value or "")).casefold())


def normalize_condition(key: str, value: object) -> str:
    """条件の値 → 正規化した完全一致の鍵。別名は辞書に明示されたものだけ。"""
    norm = fold(value)
    return ALIASES.get(key, {}).get(norm, norm)


def _clip(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:COND_MAX_CHARS]


def condition_candidates_at(text: object) -> list[dict]:
    """文から条件の候補を位置つきで全部拾う。位置は NFKC 正規化後の文字位置。

    ctx は "32K"、version は "1.2.3" または "b1234" の形で text に入れるため、
    この 2 欄の text は原文のスライスではない（start/end は正規化後の一致位置）。
    """
    s = unicodedata.normalize("NFKC", str(text or ""))
    out: list[dict] = []
    for key, pat in COND_PATTERNS.items():
        for m in pat.finditer(s):
            if key == "ctx":
                num, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
                value = f"{num}{unit.upper()}"
            elif key == "version":
                value = m.group(1) or f"b{m.group(2)}"
            else:
                value = _clip(m.group(0))
            out.append({"key": key, "text": value, "start": m.start(), "end": m.end(),
                        "norm": normalize_condition(key, value)})
    return out


def metric_id(kind: str, text: str, unit: str) -> str:
    """速度の種類だけを分類する。手がかりが複数・per-user/request と競合すれば不明。"""
    if unit != "tok/s" or kind != "benchmark":
        return kind
    speed = ("llm.prefill_tps", "llm.decode_tps", "llm.throughput_total_tps")

    def matches(value: str) -> list[str]:
        return [key for key in speed if METRIC_RULES[key].search(value)]

    found = matches(text)
    per_user = bool(METRIC_RULES["llm.throughput_per_user_tps"].search(text))
    per_request = bool(METRIC_RULES["llm.throughput_per_request_tps"].search(text))
    if per_request:
        return "llm.tps_unspecified" if per_user or any(m != "llm.decode_tps" for m in found) else "llm.throughput_per_request_tps"
    if per_user:
        return "llm.throughput_per_user_tps" if not found or found == ["llm.decode_tps"] else "llm.tps_unspecified"
    return found[0] if len(found) == 1 else "llm.tps_unspecified"


def _unit_key_rules(s: str) -> str:
    """正規化の規則（空白の除去・複数形・/sec・per second・時間の語）。早見の表もこれで作る。"""
    s = re.sub(r"[\s_]+", "", s)
    s = re.sub(r"^tokens?(?=/|per)", "tok", s)
    s = re.sub(r"^t(?=/)", "tok", s)
    s = re.sub(r"/sec(?:ond)?s?\b", "/s", s)
    s = re.sub(r"/minutes?\b", "/min", s)
    s = re.sub(r"^tok(?:en)?s?persecond$", "tok/s", s)
    s = re.sub(r"^tok(?:en)?s?perminute$", "tok/min", s)
    s = _TIME_UNIT_WORDS.get(s, s)
    return "μs" if s == "us" else s


# よくある表記（UNIT_DIM の鍵）は、規則を通した鍵を先に持つ（走査の速さ）。
# 鍵そのものではなく規則を通した鍵を返すので、「tokens/s」と「tok/s」の鍵は同じになる。
_UNIT_KEY_FAST: dict[str, str] = {
    k: _unit_key_rules(unicodedata.normalize("NFKC", k).strip().casefold()) for k in UNIT_DIM
}


def _unit_key(unit: object) -> str:
    """単位の照合の鍵。NFKC・小文字・空白/下線の除去と、記号・語の一般的な寄せだけを行う。

    表記ゆれの一覧を増やすのではなく、複数形（tokens → token）・/sec（second）・
    通貨の語（dollar/yen）・時間の語（sec/second/msec など）を規則で寄せる。
    単位の辞書（UNIT_DIM）は種類が限られるので表で持つ。
    """
    s = unicodedata.normalize("NFKC", str(unit or "")).strip().casefold()
    if s in _UNIT_KEY_FAST:
        return _UNIT_KEY_FAST[s]
    return _unit_key_rules(s)


def canonical_unit(unit: object) -> str:
    """保存・比較に使う単位の表示。通貨は ISO の記号（USD・JPY）、速さは tok/s に揃える。

    値の倍率は変えない（GB を B に直すと値も直さなければならないため）。表示の正規化だけを行う。
    """
    key = _unit_key(unit)
    if not key:
        return ""
    dim, canonical, factor = UNIT_DIM.get(key, ("unit:" + key, key, 1.0))
    if dim.startswith("money:"):
        return canonical
    if dim == "speed" and factor == 1.0:
        return "tok/s"
    if dim == "percent":
        return "%"
    return UNIT_DISPLAY.get(key, unicodedata.normalize("NFKC", str(unit)).strip())


def unit_dim(unit: object) -> str:
    """単位の次元（正規化した鍵で引く）。単位が無ければ ""、未知はその単位だけの ``unit:<鍵>``。

    走査（measure_extract）と保存・比較の両方が同じ正規化を通るよう、次元の判定はここに集める。
    """
    key = _unit_key(unit)
    if not key:
        return ""
    return UNIT_DIM.get(key, ("unit:" + key, key, 1.0))[0]


def normalize_unit(value: object, unit: str) -> tuple[float, str, str]:
    """(基準単位に揃えた数, 基準の単位, 次元)。未知の単位は次元を unit:<単位> として分ける。"""
    try:
        num = float(Decimal(str(unicodedata.normalize("NFKC", str(value or ""))).strip().replace(",", "")))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("数として読めない値") from exc
    key = _unit_key(unit)
    dim, canonical, factor = UNIT_DIM.get(key, ("unit:" + key, key, 1.0))
    return num * factor, canonical, dim
