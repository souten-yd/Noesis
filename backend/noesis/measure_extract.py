"""S2（MEASUREMENT 3 章）: 構造ブロックから位置つきの候補を全部拾う。

数値・指標の語・条件の語・物の名前を「最初の 1 つだけ」ではなく全部集める。
``measure_quantity`` / ``measure_vocab`` の規則を使い、新しい依存・外部通信はしない。
位置は ``parse_blocks`` と同じく元の本文の文字位置（絶対位置）で、
``text[candidate["start"]:candidate["end"]]`` で原文を取り直せる。

``budget`` は 3.3 の適応の予算。規則・表で確定しなかった測定の数だけを引数にし、
表・JSON 由来の分は呼び側で数えない。単位は値の直後（価格は直前も可）だけを読む。
"""
from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from typing import Any, Callable

from noesis import measure_blocks as mb
from noesis import measure_quantity as mq
from noesis import measure_vocab as mv

# 3.3 の予算（上限はMEASUREMENT 3.3 の 4,000 文字・LLM 1 回分）。
BUDGET_PER_MEASURE = 400
BUDGET_MAX_CHARS = 4000
BUDGET_MAX_CALLS = 1

# 単位の走査も measure_vocab の正規化（_unit_key・canonical_unit）と同じ規則を使う（M-1）。
# 数の直後にある「単位らしい並び」を一般に拾い、知らない単位も捨てずに残す。
_UNIT_SYMBOL = r"[%％$€£¥µμ×°]"
_UNIT_WORD = rf"(?:{_UNIT_SYMBOL}|[A-Za-z][A-Za-z0-9]*)"
# tok/s・tokens/second・tokens per second のような 2 語の形も 1 つの単位として読む。
# 分母が 2 段のもの（calls/s/vCPU）も 1 つの単位として読む。
_UNIT_TOKEN = rf"(?:{_UNIT_WORD})(?:(?:[ \t]*/[ \t]*|\s+per\s+)(?:{_UNIT_WORD})(?:/(?:{_UNIT_WORD}))?)?"
# 日本語の単位（秒・円・ドル・日本円など）。長い語を先に試して「円」を「日本円」に分割しない。
_UNIT_JA = "|".join(re.escape(u) for u in sorted(
    {u for u in mv.UNIT_DIM if not u.isascii()}, key=len, reverse=True))
# 「/s」だけの単位（10/s）。分子の語が無い毎秒の回数。
_UNIT_PER_SEC = r"/[ \t]*s(?:ec(?:ond)?s?)?"
_UNIT_ANY = rf"(?:{_UNIT_TOKEN}|{_UNIT_JA}|{_UNIT_PER_SEC})"
# 日本語の続き（「1.2 秒だった」）を単位の直後として認める。英数字が続くときは単位でない。
# 数と単位の間は空白か、ハイフン（6.9-inch）。ハイフンでつながるのは次元の分かる単位だけ（_unit で確かめる）。
_UNIT_AFTER = re.compile(rf"(?:\s*|-)({_UNIT_ANY})(?![A-Za-z0-9/])", re.I)
_UNIT_BEFORE = re.compile(r"(?:(?:USD|EUR|GBP|JPY|\$|€|£|¥|円)\s*)$", re.I)
# 知らない英字の語（overall・total・vs など）を単位にしない。日本語の文章は単位の直後が
# 「12 flops だった」のように日本語になるので、そのときだけ単位として採る。
_JP_AFTER = re.compile(r"\s*[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
_PER_WORD = re.compile(r"\bper\b", re.I)
# 数字を含む製品名・量子化・版番号の中の数は測定の値ではない（RTX 4070 Ti の 4070 など）。
_NAME_KEYS = ("hw", "quant", "engine", "backend")
_MODEL_PARAM = re.compile(r"(?<![A-Za-z0-9])(?:\d+(?:\.\d+)?[BM]|A\d+[BM])(?![A-Za-z0-9])")
_BEFORE_NAME = re.compile(r"([A-Za-z][A-Za-z0-9]*(?:[ ._-]+[A-Za-z0-9]+)*)[ ._-]*\s*$")

# 助数詞・日付・章番号。数が「何個・いつ・何章」を指すだけで、測定の値ではない（C-1）。
_COUNTER = re.compile(
    r"\s*(?:人|名|件|台|個|本|枚|冊|回|度|番|位|社|国|都|道|府|県|市|区|町|村|駅|店|"
    r"頭|匹|羽|杯|皿|組|対|通|話|字|行|頁|ページ|章|節|項|条|号|つ|種|類|割|年|月|日)")
# 約・about など。値そのものは変えず、stat に近似として残す。
_APPROX = re.compile(r"(?:約|およそ|about|around|approximately|approx\.?|~|〜)\s*$", re.I)
# 位取りを含む日本語の数（5万9800・1億2000万・3千500・1,234万）。数字だけの列より先に 1 つの数として読む。
_JP_GROUP = re.compile(
    r"(?<![\d.,])((?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?[万億兆千])+(?:\d+(?:,\d{3})*(?:\.\d+)?)?)(?![\d.])")
_JP_SCALE = {"千": 1000, "万": 10000, "億": 100000000, "兆": 10 ** 12}
# 英語の尺度の語（9.16 billion・$2bn）。数に掛けて 1 つの値にする（掛けないと 9.16 ドルになる）。M・B・K は大きさ・モデルの大きさ（35B）・文脈長（16K）と紛れるので扱わない。
_SCALE_WORDS = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12, "mn": 1e6, "bn": 1e9, "tn": 1e12}
_SCALE_AFTER = re.compile(r"[ \t]*(thousand|million|billion|trillion|mn|bn|tn)(?![A-Za-z0-9])", re.I)
# 日付・時刻の並び。年月日の助数詞の無い形（2026/11/29・2026-11-29・12:30）も測定の値にしない。
_DATE_TOKEN = re.compile(
    r"(?<!\d)(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}|"
    r"\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日|\d{1,2}:\d{2}(?::\d{2})?)(?!\d)")
# 範囲（10〜20 tok/s・10 tok/s〜20 tok/s）。単位は片側だけでもよい。
_RANGE = re.compile(
    r"(" + mq.NUMBER + r")\s*(" + _UNIT_ANY + r")?\s*"
    r"(?:[–—−~〜～-]|\bto\b)\s*(" + mq.NUMBER + r")(?:\s*(" + _UNIT_ANY + r"))?", re.I)


# 行内のコード（`...`）の中の数は、コードの一部であって測定の値ではない。
_INLINE_CODE = re.compile(r"`[^`\n]+`")
# 設定の値の語（時間の次元の数にだけ使う）。同じ節にあれば、時間は「測った値」でなく「決めた値」。
# 再試行・間隔・待機・タイムアウト・しきい値・おき（毎）など、種類が限られる語の表。
_SETTING_WORDS = re.compile(
    r"再試行|リトライ|間隔|待機|待ち時間|待って|待つ|タイムアウト|しきい値|閾値|おき|猶予|保持|有効期間|期限|"
    r"[秒分時間]ごと|\bretr(?:y|ies)\b|\bintervals?\b|\btime-?outs?\b|\bdebounce\w*|\bthrottle\w*|\bbackoff\b|バックオフ|"
    r"\bdelays?\b|\bwait(?:s|ing)?\b|\bsleep\b|\bthresholds?\b|\bevery\b|\bttl\b|keep[_-]?alive|\bexpir\w*|レート(?:ルール|制限)|\brate[- ]?limit", re.I)
# 年代（the 30s・'90s・1990s）。時間の秒ではない。
_DECADE = re.compile(r"(?:(?<![\w])(?:the|early|mid|late|in)\s+|[\'’]|\bmid-|\bearly-|\blate-)(\d0)s\b|\b((?:19|20)\d0)s\b", re.I)
# 製品名の直後の版（Speedometer 3.1・Python 3.15）と代入（FOO=1）は、単位の無い数のときだけ測定の値にしない。
_NAME_BEFORE = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Za-z0-9+.-]*)\s+$")
_ASSIGN_BEFORE = re.compile(r"[\w\])]\s*=\s*$")


def _mapper(block: dict[str, Any]) -> Callable[[int], int]:
    """NFKC 正規化後の位置 → そのブロックの元の文字位置。"""
    text = block["text"]
    bounds = [len(mq.normalized(text[:i])) for i in range(len(text) + 1)]

    def at(pos: int) -> int:
        pos = max(0, min(pos, bounds[-1]))
        return min(bisect_right(bounds, pos) - 1, len(text))

    return at


def _source(block: dict[str, Any], at: Callable[[int], int], start: int, end: int):
    a, b = block["start"] + at(start), block["start"] + at(end)
    return a, b, block["text"][at(start):at(end)]


def _name_spans(s: str, known_names: list[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for key in _NAME_KEYS:
        pat = mv.COND_PATTERNS.get(key)
        if pat is not None:
            spans.extend(m.span() for m in pat.finditer(s))
    pat = mv.COND_PATTERNS.get("version")
    if pat is not None:
        spans.extend(m.span() for m in pat.finditer(s))
    # モデル名の-Version と参数（Llama 3.2 3B など）は条件であって測定値ではない。
    # 前の名前らしい句もまとめて名前の範囲にする（3.2 を数値にしない）。
    for m in _MODEL_PARAM.finditer(s):
        spans.append(m.span())
        before = _BEFORE_NAME.search(s, 0, m.start())
        if before:
            spans.append(before.span(1))
    for name in known_names or []:
        needle = mq.normalized(name)
        if not needle:
            continue
        start = 0
        while True:
            i = s.find(needle, start)
            if i < 0:
                break
            spans.append((i, i + len(needle)))
            start = i + len(needle)
    return spans


def _grouped_value(raw: str) -> float | None:
    """位取りを含む日本語の数（5万9800）を 1 つの数にする。読めなければ None。"""
    total = 0.0
    pos = 0
    for m in re.finditer(r"(\d+(?:\.\d+)?)([万億兆千])", raw.replace(",", "")):
        total += float(m.group(1)) * _JP_SCALE[m.group(2)]
        pos = m.end()
    tail = raw.replace(",", "")[pos:]
    if tail:
        try:
            total += float(tail)
        except ValueError:
            return None
    return total if math.isfinite(total) else None


# 「8× RTX PRO 5000」「4× H200」の 8×・4× は機材の台数で、倍率の測定ではない（直後が大文字か数字で始まる名前のとき。「2× faster」は倍率のまま）。
_HW_COUNT = re.compile(r"[×x]\s+(?:[A-Z]|\d)[A-Za-z0-9-]*")


def _counter_after(s: str, end: int) -> bool:
    """数の直後が助数詞・日付・章番号なら True（測定の値ではない）。

    「1,234日本円」の「日」のように、より長い既知の単位の頭文字であるときは助数詞としない。
    """
    if _HW_COUNT.match(s, end):
        return True
    m = _COUNTER.match(s, end)
    if not m:
        return False
    unit = _UNIT_AFTER.match(s, end)
    return not (unit and len(unit.group(1)) > len(m.group(0).strip()))


# 測定でない数（形で決める。語の表では決めない）。順位（No 1s・No. 1・#1・1st）と、量のたとえ（「15秒分」「3日分」＝その量に相当する、の言い方。値そのものではない）。
_RANK_BEFORE = re.compile(r"(?:(?<![A-Za-z])No\.?[ \t]*|№[ \t]*|(?<![#\w])#)$")      # 「## 32 GB」の見出しの # は順位でない（# の直後に数が付くときだけ）
_ORDINAL_AFTER = re.compile(r"(?:st|nd|rd|th)(?![A-Za-z0-9])")
_EQUIV_AFTER = re.compile(r"[ \t]*(?:秒|時間|日|週間?|か月|ヶ月|ヵ月|年|sec(?:onds?)?|s|min(?:utes?)?|hours?|days?)[ \t]*(?:分|ぶん)(?![間速])", re.I)


_COMPOUND_BEFORE = re.compile(r"\d[ \t]*(?:h|hr|hrs|hours?|時間|min|mins|minutes?|分|m)[ \t]*$", re.I)
_TIME_UNIT_AFTER = re.compile(r"[ \t]*(?:ms|s|sec|secs|seconds?|秒|min|mins|minutes?|分)(?![A-Za-z0-9])", re.I)


_PROGRESS_BEFORE = re.compile(r"\[[ \t]*$")
_PROGRESS_AFTER = re.compile(r"[ \t]*%[ \t]*\]")
_MATH_AFTER = re.compile(r"(?:\.{3}|…)?\$")


# 設定値・状態の符号・選択肢の値（測った値でない）。形で決める。①大文字の識別子（SSE_TOKEN_TTL）が同じ節の直前にある数＝その設定の値　②「既定・default」の直後の数＝既定値　③「HTTP 500」「500s:」＝状態の符号　④引用符の中の選択肢（"1hour"・'5m'）
_SETTING_ID = re.compile(r"(?<![A-Za-z0-9_])[A-Z]{2,}[0-9]*(?:_[A-Z]{2,}[0-9]*)+(?![A-Za-z0-9_])")      # 各区間が英大文字 2 字以上（Q4_K_M・FP8_E4M3 の量子化名は除く）
_SETTING_ASSIGN = re.compile(_SETTING_ID.pattern + r"[\s=:：、,，（(）)|＝]*(?:既定値?|デフォルト値?|初期値|(?i:default)\w*)?[\s=:：は]*$")      # 識別子と数の間が記号・既定の語だけ（「SSE_TOKEN_TTL、既定 3600」「MAX_TOKENS=4096」。「RUN_FINISHED SUCCEEDED 104617ms」は間に語があるので設定でない）
_DEFAULT_BEFORE = re.compile(r"(?:既定値?|デフォルト値?|初期値|初期設定|\bdefaults?(?:\s+(?:to|is|value|of))?)\s*[:=は(（]?\s*$", re.I)
_STATUS_BEFORE = re.compile(r"(?:\bHTTP(?:/\d(?:\.\d)?)?|\bstatus(?:\s+code)?|\berror(?:\s+code)?|エラー(?:コード)?|ステータス(?:コード)?)\s*[:=]?\s*$", re.I)
_QUOTE_AFTER = re.compile(r"[ \t]*[A-Za-z]{0,10}[\"']")


def _setting_or_status(s: str, start: int, end: int) -> bool:
    before = s[max(0, start - 60):start]
    if _DEFAULT_BEFORE.search(before) or _SETTING_ASSIGN.search(before):
        return True
    raw = s[start:end]
    if re.fullmatch(r"[1-5]\d\d", raw) and (_STATUS_BEFORE.search(before) or s[end:end + 2] == "s:"):
        return True
    return start > 0 and s[start - 1] in "\"'" and bool(_QUOTE_AFTER.match(s, end))


# 識別子の中の大きさ（qwen3.5:9b・granite-docling-v2-2b・gemma-3-12b-it）は、モデルの大きさで測った値でない（メモリの 9 B にしない）。名前の一部として「:」「-」「/」でつながる英数字の直後の数＋ b/B。
_ID_SIZE_BEFORE = re.compile(r"[A-Za-z0-9.][:/_-]$")
_ID_SIZE_AFTER = re.compile(r"[bB](?![A-Za-z0-9]*[A-Za-z]{3})(?=$|[^A-Za-z0-9]|-)")


def _non_measure(s: str, start: int, end: int) -> bool:
    if _ID_SIZE_BEFORE.search(s, max(0, start - 2), start) and _ID_SIZE_AFTER.match(s, end):
        return True                       # 識別子の中のモデルの大きさ（ollama:ollama/qwen3.5:9b）
    if _setting_or_status(s, start, end):
        return True                       # 設定値（SSE_TOKEN_TTL・既定 3600 秒）・状態の符号（HTTP 500）・選択肢（"1hour"）
    if _COMPOUND_BEFORE.search(s, max(0, start - 14), start) and _TIME_UNIT_AFTER.match(s, end):
        return True                       # 「13 min 11 s」「1h 30m」の後ろの組は、前の組と合わせて 1 つの時間（単独の 11 秒にしない）
    if _PROGRESS_BEFORE.search(s, max(0, start - 3), start) and _PROGRESS_AFTER.match(s, end):
        return True                       # ビルドの進み具合の表示「[100%] Building」は測った値でない
    if s[max(0, start - 1):start] == "$" and _MATH_AFTER.match(s, end):
        return True                       # 数式の囲み「$-0.1059...$」の $ は通貨でない
    return bool(_RANK_BEFORE.search(s, max(0, start - 6), start) or _ORDINAL_AFTER.match(s, end) or _EQUIV_AFTER.match(s, end))


def _decade_spans(s: str) -> list[tuple[int, int]]:
    """年代（the 30s・'90s・1990s）の数の位置。"""
    return [m.span(1) if m.group(1) else m.span(2) for m in _DECADE.finditer(s)]


def _name_or_assignment(s: str, start: int, end: int, unit: str) -> bool:
    """単位の無い数が、製品名の直後の版（Speedometer 3.1）か代入の右辺（FOO=1）なら True。

    指標の語（MMLU 75.3 の MMLU）が直前の語なら測定の値なので除く。単位があれば仕様の値。
    """
    if unit:
        return False
    before = s[max(0, start - 40):start]
    if _ASSIGN_BEFORE.search(before) and not re.search(r"[<>!=]=\s*$", before):
        return True
    m = _NAME_BEFORE.search(before)
    if not m:
        return False
    word = m.group(1)
    return not any(p.search(word) for p in mv.METRIC_RULES.values() if p.pattern != "(?!)")


def _inside(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= start and end <= b for a, b in spans)


def _approx_before(s: str, start: int) -> bool:
    """数の直前に「約」「about」などがあれば True（統計の値ではなく近似として残す）。"""
    return bool(_APPROX.search(s[max(0, start - 20):start]))


def _is_change(s: str, start: int) -> bool:
    """「from X to Y」は範囲ではなく変化（2 つの値）なので範囲として扱わない。"""
    return bool(re.search(r"\bfrom\s*$", s[max(0, start - 12):start], re.I))


def _unit_plausible(s: str, raw: str, dim: str, end: int) -> bool:
    """数の直後の並びを単位として採るか。普通の英語の語を単位にしない。

    記号（/・%・通貨）や per を含む形、measure_vocab が知っている単位は採る。
    知らない英字の語は、直後が日本語のときだけ採る（日本語の文章の「12 flops だった」）。
    英語の文章の overall・total・vs などを単位にすると、指標の語を落として測定ごと消える。
    """
    if dim == "ratio" and re.match(r"\s*\d", s[end:]):
        return False                      # 240 x 240・60×110 は寸法の区切りで、倍率の単位ではない
    if not dim.startswith("unit:"):
        return True
    if "/" in raw or "%" in raw or "％" in raw or _PER_WORD.search(raw):
        return True
    return bool(_JP_AFTER.match(s, end))


def _unit_ok(s: str, raw: str, end: int) -> bool:
    return _unit_plausible(s, raw, mv.unit_dim(raw), end)


def _unit(s: str, start: int, end: int):
    """値の直後（無ければ直前）の単位を (原文の表記, 原文の相対位置) で返す。

    表記の正規化（tok/s・USD・JPY など）は保存・比較の側（mv.canonical_unit）で 1 回だけ行う。
    ここでは measure_vocab の正規化を次元の判定にだけ使い、原文に無い表記を作らない。
    """
    after = _UNIT_AFTER.match(s, end)
    if after:
        raw = after.group(1)
        dim = mv.unit_dim(raw)
        hyphen = s[end:after.start(1)].strip() == "-"
        if _unit_plausible(s, raw, dim, after.end(1)) and not (hyphen and dim.startswith("unit:")):
            if dim.startswith("unit:"):
                before = _UNIT_BEFORE.search(s, 0, start)
                if before:
                    # 知らない語より、数の前にある通貨の印（$100）を信じる。
                    shown = before.group(0).strip()
                    begin = before.start() + len(before.group(0)) - len(before.group(0).lstrip())
                    return shown, (begin, begin + len(shown))
            return raw, after.span(1)
    before = _UNIT_BEFORE.search(s, 0, start)
    if before:
        raw = before.group(0)
        lead = len(raw) - len(raw.lstrip())
        shown = raw.strip()
        begin = before.start() + lead
        return shown, (begin, begin + len(shown))
    return "", None


def candidates(blocks: list[dict[str, Any]], known_names: list[str] | None = None) -> dict[str, list[dict]]:
    """ブロック列から numbers / metrics / conditions / subjects の候補を全部返す。

    known_names が空のときだけ、model_params（35B・A3B など）の直前の
    「英数字と - の語」を対象の候補にする。
    """
    numbers: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    conditions: list[dict[str, Any]] = []
    subjects: list[dict[str, Any]] = []
    names = list(known_names or [])

    for block in blocks:
        text = block.get("text", "")
        if not text:
            continue
        s = mq.normalized(text)
        at = _mapper(block)
        bid = block.get("id", "")
        spans = _name_spans(s, names)
        is_code = block.get("kind") == "code"
        spans += [m.span() for m in _INLINE_CODE.finditer(s)]
        decades = _decade_spans(s)

        # 数値。範囲と位取りのある数は 1 件として先に読み、数字だけの列からは除く。
        grouped = list(_JP_GROUP.finditer(s))
        # from X to Y は範囲ではなく変化（2 つの値）。範囲として除かず、数字の列から読ませる。
        ranges = [m for m in _RANGE.finditer(s) if not _is_change(s, m.start(1))]
        special = [m.span() for m in grouped] + [m.span() for m in ranges]
        date_spans = [m.span() for m in _DATE_TOKEN.finditer(s)]
        for m in ([] if is_code else mq.scalar_tokens(text, allow_qualified=True)):
            if any(a < m.end() and m.start() < b for a, b in spans):
                continue
            if any(a < m.end() and m.start() < b for a, b in special):
                continue
            scaled = _SCALE_AFTER.match(s, m.end())
            me = scaled.end() if scaled else m.end()      # 尺度の語（billion）までを 1 つの数として読む
            unit, unit_span = _unit(s, m.start(), me)
            if (unit_span is not None and block.get("kind") == "list"
                    and s[m.end():unit_span[0]].strip() == "-"):
                unit, unit_span = "", None     # 箇条書きの「13-inch MacBook Air」は製品の名前で、寸法の値ではない
            start, end, value_text = _source(block, at, m.start(), me)
            unit_text = ""
            unit_start = unit_end = None
            if unit_span is not None:
                unit_start, unit_end, unit_text = _source(block, at, unit_span[0], unit_span[1])
            try:
                value = float(mq.decimal_value(m.group())) * (_SCALE_WORDS[scaled.group(1).lower()] if scaled else 1)
            except ValueError:
                continue
            numbers.append({"value": value, "value_min": None, "value_max": None,
                            "value_text": value_text, "unit": unit, "unit_text": unit_text,
                            "unit_start": unit_start, "unit_end": unit_end,
                            "counter": (_counter_after(s, me) or _inside(m.start(), me, date_spans)
                                        or _inside(m.start(), m.end(), decades)
                                        or _name_or_assignment(s, m.start(), m.end(), unit)
                                        or _non_measure(s, m.start(), m.end())),
                            "approx": _approx_before(s, m.start()),
                            "start": start, "end": end, "block_id": bid})

        for m in ([] if is_code else grouped):
            if any(a < m.end() and m.start() < b for a, b in spans):
                continue
            value = _grouped_value(m.group(1))
            if value is None:
                continue
            unit, unit_span = _unit(s, m.start(1), m.end(1))
            start, end, value_text = _source(block, at, m.start(1), m.end(1))
            unit_text = ""
            unit_start = unit_end = None
            if unit_span is not None:
                unit_start, unit_end, unit_text = _source(block, at, unit_span[0], unit_span[1])
            numbers.append({"value": value, "value_min": None, "value_max": None,
                            "value_text": value_text, "unit": unit, "unit_text": unit_text,
                            "unit_start": unit_start, "unit_end": unit_end,
                            "counter": (_counter_after(s, m.end(1)) or _inside(m.start(1), m.end(1), date_spans)
                                        or _inside(m.start(1), m.end(1), decades)
                                        or _non_measure(s, m.start(1), m.end(1))),
                            "approx": _approx_before(s, m.start(1)),
                            "start": start, "end": end, "block_id": bid})

        for m in ([] if is_code else ranges):
            if any(a < m.end() and m.start() < b for a, b in spans):
                continue
            if _is_change(s, m.start(1)):
                continue
            try:
                low, high = (mq.decimal_value(m.group(i)) for i in (1, 3))
            except ValueError:
                continue
            if low > high:
                continue
            unit, unit_span = "", None
            for group in (2, 4):
                if m.group(group) and _unit_ok(s, m.group(group), m.end(group)):
                    unit, unit_span = m.group(group), m.span(group)
                    break
            if unit_span is None:
                unit, unit_span = _unit(s, m.start(1), m.end(3))
            start, end, value_text = _source(block, at, m.start(1), m.end(3))
            unit_text = ""
            unit_start = unit_end = None
            if unit_span is not None:
                unit_start, unit_end, unit_text = _source(block, at, unit_span[0], unit_span[1])
            numbers.append({"value": float(low), "value_min": float(low), "value_max": float(high),
                            "value_text": value_text, "unit": unit, "unit_text": unit_text,
                            "unit_start": unit_start, "unit_end": unit_end,
                            "counter": (_counter_after(s, m.end(3)) or _inside(m.start(1), m.end(3), date_spans)
                                        or _inside(m.start(1), m.end(3), decades)
                                        or _non_measure(s, m.start(1), m.end(3))),
                            "approx": _approx_before(s, m.start(1)),
                            "start": start, "end": end, "block_id": bid})

        # 指標の語（prefill / decode / TTFT / TPOT / ITL / 合計 / スコア / 価格 など）。
        for metric_id, pat in mv.METRIC_RULES.items():
            for m in pat.finditer(s):
                if m.start() == m.end():
                    continue
                start, end, matched = _source(block, at, m.start(), m.end())
                metrics.append({"metric_id": metric_id, "text": matched, "start": start,
                                "end": end, "block_id": bid})

        # 条件の語（measure_vocab の規則。位置は正規化後のものを元に戻す）。
        for cond in mv.condition_candidates_at(text):
            start, end, matched = _source(block, at, cond["start"], cond["end"])
            # ctx・version は組み立てた値（"32K"・"b1234"）を使う。それ以外は原文の切片を残す
            # （全角を書き換えない。小 6a）。値の照合は value_norm で行う。
            value_text = cond["text"] if cond["key"] in ("ctx", "version") else matched
            if matched == cond["text"]:
                confidence = "exact"
            elif cond["key"] in ("ctx", "version") and cond["text"].casefold() in matched.casefold():
                confidence = "exact"           # 組み立てた値（"32K"）が原文にそのまま（大小の差だけ）ある
            else:
                confidence = "aligned"         # 全角・空白などを寄せて揃えた
            conditions.append({"key": cond["key"], "value_text": value_text,
                               "value_norm": cond["norm"], "start": start, "end": end,
                               "confidence": confidence,
                               "block_id": bid})

        # 物の名前（呼び側が知っている名前は字句どおり。無いときは model_params の前）。
        if names:
            for name in names:
                needle = mq.normalized(name)
                if not needle:
                    continue
                at_pos = 0
                while True:
                    i = s.find(needle, at_pos)
                    if i < 0:
                        break
                    at_pos = i + len(needle)
                    if _inside_word(s, i, i + len(needle)):
                        continue          # macOS の mac のように、別の語の一部は物の名前の言及でない
                    start, end, matched = _source(block, at, i, i + len(needle))
                    subjects.append({"text": matched, "start": start, "end": end, "block_id": bid})
        else:
            for m in _MODEL_PARAM.finditer(s):
                before = _BEFORE_NAME.search(s, 0, m.start())
                if not before:
                    continue
                start, end, matched = _source(block, at, before.start(1), before.end(1))
                subjects.append({"text": matched, "start": start, "end": end, "block_id": bid})

    numbers.sort(key=lambda n: (n["start"], n["end"]))

    def dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple] = set()
        unique: list[dict[str, Any]] = []
        for item in items:
            marker = (item["block_id"], item["start"], item["end"], item.get("metric_id", ""))
            if marker in seen:
                continue
            seen.add(marker)
            unique.append(item)
        return unique

    return {"numbers": dedupe(numbers), "metrics": dedupe(metrics),
            "conditions": dedupe(conditions), "subjects": dedupe(subjects)}


def budget(ambiguous_count: int) -> dict[str, int]:
    """3.3: 曖昧な測定 × 周りの文（400 文字）を 4,000 文字・LLM 1 回までに抑える。"""
    count = max(0, int(ambiguous_count))
    chars = min(count * BUDGET_PER_MEASURE, BUDGET_MAX_CHARS)
    return {"ambiguous": count, "chars": chars,
            "calls": BUDGET_MAX_CALLS if chars else 0}


# ---- S4（規則の結び付け）・S6（原文の揃え）: MEASUREMENT 3.2 / 3.3 ----

# 英文の文末（ピリオドの後ろに空白と大文字・数字でない略語の後ろ）も文を切る。切らないと 1 行の英語の段落が 1 文になり、別の測定の条件が同じ文として混ざる（MEASUREMENT 0 章 P4）。
_SENTENCE_END = re.compile(r"[。．！？!?\n]|(?<=[A-Za-z0-9%)\]\"”])(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\betc)(?<!\bFig)(?<!\bNo)(?<!\bapprox)(?<!\b[A-Z])\.[ \t]+(?=[A-Z\"“(\[])")
_CLAUSE_SPLIT = re.compile(r"、|,|;|；|\bwith\b|\bon\b|\busing\b", re.I)
_SHARED_WORDS = re.compile(r"すべて|共通|全体|\ball\b|\bsame\b|\balways\b", re.I)
_PRICE_KEYS = frozenset(mv.DOMAINS["price"])
# 指標の語が前提にする単位の次元（MEASUREMENT 2.4・2.5）。次元の違う語は採らない。
_METRIC_DIMS = {
    "llm.decode_tps": "speed",
    "llm.prefill_tps": "speed",
    "llm.throughput_total_tps": "speed",
    "llm.throughput_per_user_tps": "speed",
    "llm.throughput_per_request_tps": "speed",
    "llm.tps_unspecified": "speed",
    "llm.ttft_ms": "time",
    "llm.tpot_ms": "time",
    "llm.itl_ms": "time",
    "llm.score": "percent",
    "price.amount": "money",
    "hw.memory_size": "bytes",
    "hw.display_size": "length", "hw.dimensions": "length", "hw.weight": "mass",
    "hw.battery_capacity": ("charge", "energy"), "hw.camera_resolution": "pixels", "hw.resolution": "pixels",
    "hw.data_rate": "datarate", "hw.brightness": "luminance", "ratio": "ratio", "rate": "rate",
    "efficiency": "efficiency", "temperature": "temperature",
}


# 単位が無いと値の意味が決まらない次元（単位の無い数にはこの次元の指標を付けない。表のセルを除く）
_UNIT_REQUIRED = frozenset({"speed", "time", "money", "bytes"})


def _fold_index(text: str) -> tuple[str, list[int]]:
    """NFKC・小文字・空白/ハイフン/下線を除いた照合文字列と、元の位置への対応表。

    正規化は **文字ごと** に行う（文字列全体を NFKC すると ﬁ や ﬂ が 2 文字に伸びて
    後続の位置がずれる）。伸びた分は同じ元の位置を指す。
    """
    folded: list[str] = []
    positions: list[int] = []
    for i, ch in enumerate(str(text or "")):
        for part in unicodedata.normalize("NFKC", ch).casefold():
            if part.isspace() or part in "-_":
                continue
            folded.append(part)
            positions.append(i)
    return "".join(folded), positions


def align(text: str, needle: str, hint: int = 0) -> tuple[int, int] | None:
    """S6: needle を text に揃え、(start, end) を元の文字位置で返す。揃わなければ None。

    完全一致を先に試し、だめなら NFKC・大文字小文字・空白を寄せて照合する（位置は元へ戻す）。
    hint から先だけを探すので、別の場所の同じ語を拾わない。
    """
    text = str(text or "")
    needle = str(needle or "")
    if not needle:
        return None
    start = max(0, int(hint or 0))
    found = text.find(needle, start)
    if found >= 0:
        return found, found + len(needle)
    folded_text, positions = _fold_index(text)
    folded_needle, _ = _fold_index(needle)
    if not folded_needle:
        return None
    at = folded_text.find(folded_needle, bisect_left(positions, start))
    if at < 0:
        return None
    last = at + len(folded_needle) - 1
    return positions[at], positions[last] + 1


def _sentence_spans(blocks: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """各行（表の行を含む）を句点・改行で文に分け、元の位置の範囲を返す。"""
    out: list[tuple[int, int]] = []
    for block in blocks:
        text = block.get("text", "")
        if not text:
            continue
        base = block["start"]
        last = 0
        for m in _SENTENCE_END.finditer(text):
            if m.start() > last:
                out.append((base + last, base + m.start()))
            last = m.end()
        if last < len(text):
            out.append((base + last, base + len(text)))
    return out


def _clause_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """3.2-2 の「同じ節」: 読点・,・;・with/on/using で区切る。"""
    out: list[tuple[int, int]] = []
    last = start
    for m in _CLAUSE_SPLIT.finditer(text, start, end):
        if m.start() > last:
            out.append((last, m.start()))
        last = m.end()
    if last < end:
        out.append((last, end))
    return out or [(start, end)]


def _span_at(spans: list[tuple[int, int]], pos: int, default: tuple[int, int]) -> tuple[int, int]:
    return next(((a, b) for a, b in spans if a <= pos < b), default)


def _cell_at(block: dict[str, Any], pos: int) -> dict[str, Any] | None:
    for cell in block.get("cells", []):
        if cell["start"] <= pos <= cell["end"]:
            return cell
    return None


def _table_rows(ctx: dict[str, Any], block: dict[str, Any]):
    rows = [b for b in ctx["blocks"] if b.get("table_id") == block.get("table_id")]
    header = next((r for r in rows if r.get("header")), None)
    return rows, header


def _context(text: str, blocks: list[dict[str, Any]], cand: dict[str, list[dict]]) -> dict[str, Any]:
    ctx = {"text": text, "blocks": blocks, "cand": cand,
           "by_id": {b["id"]: b for b in blocks}, "sents": _sentence_spans(blocks)}
    # 共通の設定は数値ごとに変わらない。記事ごとに 1 回だけ作る（M-3）。
    ctx["shared"] = _shared_candidates(ctx)
    return ctx


def _span_in(ctx: dict[str, Any], a: int, b: int) -> tuple[int, int]:
    """位置から所属する文・節を求める（節は文の中だけ）。"""
    sent = _span_at(ctx["sents"], a, (a, b))
    clause = _span_at(_clause_spans(ctx["text"], sent[0], sent[1]), a, sent)
    return sent, clause


def _unit_dim(unit: str) -> str:
    """単位の次元（measure_vocab の正規化を通す）。単位が書かれていなければ ""（不明）。"""
    return mv.unit_dim(unit)


def _default_metric(unit: str) -> str:
    return mv.default_metric(unit)


def _metric_fits_unit(metric: str, unit: str) -> bool:
    """語の指標が単位の次元と合うか。単位が無いときは語を採り、単位があるときだけ次元を見る。"""
    dim = _unit_dim(unit)
    if not dim:
        return True                       # 単位が書かれていない → 指標の語だけで決めてよい（C-1）
    want = _METRIC_DIMS.get(metric)
    if want is None:
        return False                      # 次元の分からない指標を、単位つきの数に付けない（安全側）
    return mv.dim_base(dim) in ((want,) if isinstance(want, str) else want)


def _gap(metric: dict[str, Any], number: dict[str, Any]) -> int:
    """指標の語と数の間の文字数（重なれば 0）。"""
    if metric["end"] <= number["start"]:
        return number["start"] - metric["end"]
    if number["end"] <= metric["start"]:
        return metric["start"] - number["end"]
    return 0


_SECTION_PREFIX = re.compile(r"[ \t\u3000]*(?:#{1,6}[ \t\u3000]+)?")
_SECTION_PUNCT = re.compile(r"[.:：,，、・;；)）\]】]")
_SECTION_PERIOD = re.compile(r"[.．]")
_SECTION_WS = re.compile(r"(?:[ \t\u3000]+|$)")


def _section_number(ctx: dict[str, Any], number: dict[str, Any]) -> bool:
    """行頭の節番号（「2.1 Decode performance」「2.1. ...」「## 3.2 ...」の番号）か。

    見出しの行頭は空白・区切り（「2.1: Decode performance」「2.1　デコード速度」「2.1、」）で
    節番号にする。段落では行頭の番号の直後が「.」のときだけ節番号にする（「2.1. Decode
    performance.」）。空白や読点だけでは節番号にしない（「75.3 was the MMLU score.」の 75.3 は
    段落の文頭の値として残す。測定になるかは指標の語との結び付き（C-1）で決まる）。
    見出しの中でも値（「MMLU スコア 75.3」の 75.3）は節番号でないので残す。
    単位つきの数（「32 GB」）は仕様の値なので節番号として扱わない。
    """
    if number["unit"]:
        return False
    block = ctx["by_id"].get(number["block_id"])
    if not block:
        return False
    text = str(block.get("text", ""))
    lead = number["start"] - block.get("start", 0)
    if lead < 0 or lead > len(text):
        return False
    if not _SECTION_PREFIX.fullmatch(text[:lead]):
        return False
    rest = text[lead + (number["end"] - number["start"]):]
    if block.get("kind") != "heading":
        return bool(_SECTION_PERIOD.match(rest))
    return bool(_SECTION_PUNCT.match(rest) or _SECTION_WS.match(rest))


def _bindable(ctx: dict[str, Any], number: dict[str, Any]) -> bool:
    """測定の値になり得る数か（助数詞・日付・節番号を除く。C-1）。

    Markdown の ``#`` の有無で分けず、行頭の節番号（「## 3.2」「2.1 Decode performance」の
    2.1）は値にしない。見出しの中でも値（「MMLU スコア 75.3」）や単位つきの値
    （「## 32 GB のメモリ」）は仕様の値なので残す。
    """
    if number.get("counter"):
        return False
    return not _section_number(ctx, number)


def _nearest_pool(ctx: dict[str, Any], metrics: list[dict[str, Any]], number: dict[str, Any],
                  start: int, end: int, *, pair: bool = False) -> list[dict[str, Any]]:
    """指標の語を、その範囲の数へ結ぶ（C-1）。

    同じ節に語が 1 つだけなら、並んだ複数の値をまとめて修飾する（「デコードは 60 tok/s と
    75 tok/s」）。語が複数あるときは、数と語の順が対応していれば（「TTFT と TPOT はそれぞれ
    500 ms と 20 ms」「prefill と decode の速度は 250 tok/s と 60 tok/s」）順に 1 対 1 で結ぶ。
    対応が取れないときは、数から見て最も近い語だけを候補に残す（決まらなければ既定へ）。
    """
    numbers = [n for n in ctx["cand"]["numbers"]
               if start <= n["start"] < end and _bindable(ctx, n)]
    if not numbers or not metrics:
        return list(metrics)
    if len({m["metric_id"] for m in metrics}) == 1:
        return list(metrics)
    if pair and len(metrics) == len(numbers):
        ordered_metrics = sorted(metrics, key=lambda m: (m["start"], m["end"]))
        ordered_numbers = sorted(numbers, key=lambda n: n["start"])
        index = next(i for i, n in enumerate(ordered_numbers) if n is number)
        return [ordered_metrics[index]]
    nearest = min(metrics, key=lambda m: (_gap(m, number), abs(m["start"] - number["start"]), m["start"]))
    gap = _gap(nearest, number)
    return [m for m in metrics if _gap(m, number) == gap]


_CELL_LETTERS = re.compile(r"[A-Za-z\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
FREE_TEXT_LETTERS = 6          # 数のほかに、これより多い文字（英字・かな・漢字）があるセルは文章のセル


def _free_text_cell(block: dict[str, Any], number: dict[str, Any]) -> bool:
    cell = _cell_at(block, number["start"])
    if not cell:
        return False
    text = str(block.get("text", ""))[cell["start"] - block["start"]:cell["end"] - block["start"]]
    a, b = number["start"] - cell["start"], number["end"] - cell["start"]
    return len(_CELL_LETTERS.findall(text[:a] + text[b:])) > FREE_TEXT_LETTERS


def _metric_for(ctx: dict[str, Any], number: dict[str, Any]) -> tuple[str, str]:
    """同じ節・同じ表の行・その列の見出しの metric 候補から指標を決める。複数・無しは既定。"""
    pool: list[dict[str, Any]] = []
    block = ctx["by_id"].get(number["block_id"])
    metrics = ctx["cand"]["metrics"]
    if block and block.get("kind") == "table_row":
        _rows, header = _table_rows(ctx, block)
        cell = _cell_at(block, number["start"])
        col = cell["col"] if cell else 0
        if header:
            head_cell = next((c for c in header["cells"] if c["col"] == col), None)
            if head_cell:
                pool = [m for m in metrics if m["block_id"] == header["id"]
                        and head_cell["start"] <= m["start"] <= head_cell["end"]]
        if not pool and not (header and not number["unit"]):
            pool = [m for m in metrics if m["block_id"] == block["id"]]      # 見出しのある表の単位の無い数は、同じ行の別のセルの指標（$ の費用の列）を借りない
    else:
        sent, clause = _span_in(ctx, number["start"], number["end"])
        clause_metrics = [m for m in metrics if clause[0] <= m["start"] < clause[1]]
        pool = _nearest_pool(ctx, clause_metrics, number, clause[0], clause[1], pair=True)
        # 単位の無い数は同じ節の語だけを採る。文・ブロックの語は別の数の指標であり得る
        # （「参加者は 3 人で、デコードは 60 tok/s」の 3 に decode を付けない。C-1）。
        if not pool and number["unit"]:
            sent_metrics = [m for m in metrics if sent[0] <= m["start"] < sent[1]]
            pool = _nearest_pool(ctx, sent_metrics, number, sent[0], sent[1])
            if not pool and block:
                block_metrics = [m for m in metrics if m["block_id"] == number["block_id"]]
                pool = _nearest_pool(ctx, block_metrics, number, block["start"], block["end"])
        # 節の見出し（「メモリ」「価格」など）は、その節の単位つきの数の指標として使う。
        # 単位の無い数は、同じ節（読点まで）に指標の語があるときと表のセルのときだけ測定にする
        # （見出しの語を節の全部の数に付けると、設定値（VLLM_BATCH_INVARIANT=1）・版・上限が点数になる）。
        if not pool and number["unit"] and block and block.get("heading"):
            pool = [m for m in metrics if ctx["by_id"].get(m["block_id"], {}).get("heading") == block["heading"]]
    # 単位の次元と食い違う語は候補から外す（$ に decode、GB に tok/s を付けない。C-2）。
    # 一意に決まる前に外すので、「メモリ 32 GB でデコードは 60 tok/s」の 60 は decode のまま。
    pool = [m for m in pool if _metric_fits_unit(m["metric_id"], number["unit"])]
    if not number["unit"] and block and block.get("kind") == "table_row" and _free_text_cell(block, number):
        pool = []                         # 文章のセルの中の単位の無い数（「画像30+動画10参照」）に列の見出しの指標を付けない（数だけのセルが持つ指標だから）
    if not number["unit"] and not (block and block.get("kind") == "table_row"):
        # 単位の要る指標（速さ・時間・金額・大きさ）は、単位の無い数に付けない（表のセルは列の見出しが単位を持つので除く）。
        # 2026-11-29 の Claude の評価: 節の見出しの「メモリ」「価格」が節の全部の数に付き、引用番号 [4]・
        # 「Alpamayo 1.5」・層の数・設定値が hw.memory_size / price.amount になっていた（取り出しの多くが誤り）。
        pool = [m for m in pool if _METRIC_DIMS.get(m["metric_id"]) not in _UNIT_REQUIRED]
    found = {m["metric_id"] for m in pool} - {"llm.tps_unspecified"}
    if len(found) == 1:
        metric = found.pop()
        return metric, next(m["text"] for m in pool if m["metric_id"] == metric)
    return _default_metric(number["unit"]), ""


def _word_char(c: str) -> bool:
    return c.isascii() and (c.isalnum() or c == "_")


def _inside_word(s: str, a: int, b: int) -> bool:
    """s[a:b] の前後が、ASCII の英数字・下線どうしでつながっているか（別の語の一部。macOS の mac・関数名 sqlite_put_x の sqlite）。"""
    left = a > 0 and _word_char(s[a - 1]) and _word_char(s[a])
    right = b < len(s) and _word_char(s[b]) and _word_char(s[b - 1])
    return left or right


def _subject_hit(ctx: dict[str, Any], number: dict[str, Any]) -> dict[str, Any] | None:
    """数値と同じ節・同じ表の行の物の名前を原文から選ぶ（無ければ空）。
    表の行では、数値のセルの中か、行頭のセル（行の見出し）の物だけ。別の列のセルの物は、その値の持ち主でない（「炊飯器 | ChatGPT | … | 約23,800円」）。"""
    subjects = ctx["cand"]["subjects"]
    row = ctx["by_id"].get(number["block_id"])
    if row and row.get("kind") == "table_row" and row.get("cells"):
        cell = _cell_at(row, number["start"])
        pool = [s for s in subjects if s["block_id"] == row["id"] and any(
            (c is cell or c["col"] == 0) and c["start"] <= s["start"] <= c["end"] for c in row["cells"])]
        return min(pool, key=lambda s: (abs(s["start"] - number["start"]), s["start"] - s["end"])) if pool else None
    _sent, clause = _span_in(ctx, number["start"], number["end"])
    pool = [s for s in subjects if clause[0] <= s["start"] < clause[1]]
    if not pool:
        sent = _span_at(ctx["sents"], number["start"], clause)
        pool = [s for s in subjects if sent[0] <= s["start"] < sent[1]]
    block = ctx["by_id"].get(number["block_id"])
    if not pool and block and block.get("kind") == "table_row":
        cell = _cell_at(block, number["start"])
        if cell and cell["col"] > 0:
            pool = [s for s in subjects if any(c["col"] == 0 and c["start"] <= s["start"] <= c["end"]
                                               for c in block["cells"])]
    if not pool:
        return None
    return min(pool, key=lambda s: (abs(s["start"] - number["start"]), s["start"] - s["end"]))      # 同じ近さなら長い名前（Claude と Claude Opus 5.5 なら後者）


# 数値の持ち主の確かめ。subject（既知の物）と数値の間に、別の固有名（記事の物の表に無いものも含む）が挟まるときは、その数値は挟まった名前の値で subject のでない
# （「Opus は約 −5%、Sonnet は約 −51%」の −51% を Opus に結ばない）。形だけで決める: 大文字で始まる語・英字の後に数字がつく型番（H100）・小文字の後に大文字がある語（CreepJS）。
# 2〜5 文字の大文字だけの略語（GPU・USD）と、指標・条件・単位・物の名前として拾った語は固有名にしない。
_PROPER_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[.\-+][A-Za-z0-9]+)*")
_LEAD_PAREN = re.compile(r"\s*[（(][^()（）\n]{0,40}[)）]")
_VENUE_WORD = re.compile(r"(?:\bon|\bat|\bfrom|\bvia|\bin|\bwith|\bby|\bfor|\bto|\bof|\bat)\s+$|(?:で|から|へ|に|の)\s*$")      # 前置詞・助詞に導かれる名前は売り場・出どころ・持ち主でない（「on Amazon for $199.99」）
_GAP_BREAK = re.compile(r"[。．！？!?\n]|\.[ \t]")


def _is_proper_name(tok: str) -> bool:
    if re.fullmatch(r"[A-Z]{2,5}|[a-z]{1,2}[A-Z]{2,5}", tok) or not mv.unit_dim(tok).startswith("unit:") or re.search(r"-[a-z]{3,}$", tok):
        return False                      # 略語・単位（GiB・GbE）・形容の語（Rust-based）は固有名でない
    if re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9.]+){2,}", tok) and re.search(r"\d", tok):
        return True                       # 小文字の識別子（deepseek-r1-distill-qwen-14b・qwen3-14b）は型番つきの名前
    return bool(re.match(r"[A-Z][a-z]", tok) or (tok[0].isupper() and re.search(r"\d", tok)) or re.search(r"[a-z][A-Z]", tok))


# 名前の直後が「X 風の」「X 搭載の」「X と比べ」のように、名前を別の物の修飾・比べる相手にする形。語の表で発動させず、名前の直後の文法の形（接尾辞＋の・比べる語）で決める。
_MODIFIER_OF = re.compile(r"\s*(?:風|製|搭載|向け|用|入り|付き|対応|採用|準拠|由来|ベース)の|[ \t]*[-\u2010-\u2015](?:like|based|powered|style|inspired|compatible|equipped|enabled)\b|[ \t]+(?:like|style)\s", re.I)
_COMPARE_AFTER = re.compile(r"\s*(?:と比べ|と比較|に比べ|に対し|を基準|より|vs\.?|versus|対|compared (?:to|with)|against)", re.I)
_CASE_PARTICLE = re.compile(r"[ぁ-んァ-ヶ一-龥A-Za-z0-9）)」』][がもをにでとへ](?![はのてた])")


def _attribute_phrase(gap: str, skip: int) -> str:
    """subject と数値の間（gap。skip 文字目から有効）が、subject を別の物の部品・属性・修飾・比べる相手にする形なら、その句（無ければ空）。
    ①「S 風の・搭載の・向けの NP」と「S と比べ・より・vs …」: S は修飾・比べる相手で、続く数は別の物のもの。
    ②「S の X の Y が・も・を・に… 数」: S の部品 X の Y のように の が入れ子になった NP が自分の格助詞（は以外）をもつ別の主語・目的語で、数はその NP のもの（「S の主人公の家に似た実在の家が 1億円」）。「S の NP は 数」「S の NP 数」「S の 2TBモデルが 数」は S の属性・版なので結ぶ。"""
    rest = gap[skip:] if skip else gap
    rest = _LEAD_PAREN.sub("", rest, count=1) if _LEAD_PAREN.match(rest) else rest
    m = _MODIFIER_OF.match(rest) or _COMPARE_AFTER.match(rest)
    if m:
        return rest[:12].strip() or m.group().strip()
    m = re.match(r"\s*(?:の|[’']s\b)\s*(?P<np>\S.*)$", rest, re.S)
    if m:
        np = m.group("np")
        pm = _CASE_PARTICLE.search(np)
        if pm and pm.start() >= 1 and "の" in np[:pm.start()]:      # 「S の X の Y が」の入れ子（S の 2TBモデルが・S の限定商品として は S の別の版・商品なので結ぶ）
            return np[:pm.end()][:12]
    return ""


def _foreign_name(ctx: dict[str, Any], subject: dict[str, Any] | None, number: dict[str, Any]) -> str:
    """subject と数値の間に挟まる別の固有名（無ければ空）。"""
    if not subject or subject["block_id"] != number["block_id"] or subject["end"] > number["start"]:
        return ""
    block = ctx["by_id"].get(number["block_id"], {})
    if block.get("kind") in ("table_row", "code"):
        return ""                         # 表の行は行・セルで持ち主が決まる
    text, a, b = ctx["text"], subject["end"], number["start"]
    cut = max((m.end() for m in _GAP_BREAK.finditer(text, a, b)), default=a)
    attr = "" if cut > a else _attribute_phrase(text[a:b], 0)      # 文を切る語が間にあれば別の文
    if attr:
        return attr
    if cut == a:
        paren = _LEAD_PAREN.match(text, a, b)      # 名前の直後の括弧（型番・別名・略称）は名前の一部
        cut = paren.end() if paren else a
    cand = ctx["cand"]
    known = [(x["start"], x["end"]) for key in ("metrics", "conditions", "subjects") for x in cand[key] if a <= x["start"] < b]
    for key in ("numbers",):
        known += [(x["unit_start"], x["unit_end"]) for x in cand[key] if x.get("unit_start") is not None and a <= x["unit_start"] < b]
    for m in _PROPER_TOKEN.finditer(text, cut, b):
        tok = m.group()
        if tok[0].isupper() and re.search(rf"(?<![A-Za-z]){re.escape(tok[0].lower() + tok[1:])}(?![A-Za-z])", text):
            continue                      # 同じ語が小文字でも本文に出る（Input・Output・Price）は普通の語で、名前でない
        if _VENUE_WORD.search(text[max(cut, m.start() - 8):m.start()]):
            continue
        if _is_proper_name(tok) and not any(x <= m.start() and m.end() <= y or m.start() < y and x < m.end() for x, y in known):
            return tok
    return ""


def _subject_for(ctx: dict[str, Any], number: dict[str, Any]) -> str:
    hit = _subject_hit(ctx, number)
    return hit["text"] if hit else ""


def _shared_candidates(ctx: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """節の見出し・表の題・キャプション・脚注・「すべて」の句の共通の設定。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for cond in ctx["cand"]["conditions"]:
        block = ctx["by_id"].get(cond["block_id"], {})
        phrase = False
        if block.get("kind") in ("heading", "caption", "footnote"):
            phrase = True
        elif block.get("kind") == "code":
            phrase = False            # コマンドの引数（--gpus all）の「all」は「すべての測定に共通」の句でない
        else:
            _sent, clause = _span_in(ctx, cond["start"], cond["end"])
            phrase = bool(_SHARED_WORDS.search(ctx["text"][clause[0]:clause[1]]))
        if phrase:
            out.setdefault(cond["key"], []).append(cond)
    return out


_COMMA_SPLIT = re.compile(r"、|,(?!\d{3})|;|；")


def _comma_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """読点・コンマ・セミコロンだけで切った範囲。with/on/using は切らない（「939 ms on 8× RTX PRO 5000」の条件は 939 ms のもの）。"""
    out, last = [], start
    for m in _COMMA_SPLIT.finditer(text, start, end):
        if m.start() > last:
            out.append((last, m.start()))
        last = m.end()
    if last < end:
        out.append((last, end))
    return out or [(start, end)]


def _owned_by_other(text: str, clauses: list[tuple[int, int]], numbers: list[dict], cond: dict, number: dict) -> bool:
    """条件が、別の数値を含む節の中にあるか（その条件はその数値のもの。同じ文に値が 1 つだけでも、他の節の数値へは借りない。MEASUREMENT 0 章 P4）。
    条件の直前直後の数（「8× RTX PRO 5000」の 8×）は条件の一部の数なので、持ち主の数値に数えない。"""
    a, b = _span_at(clauses, cond["start"], (cond["start"], cond["end"]))
    if a <= number["start"] < b:
        return False
    for n in numbers:
        if n is number or not (a <= n["start"] < b):
            continue
        if 0 <= cond["start"] - n["end"] <= 3 or 0 <= n["start"] - cond["end"] <= 3:
            continue
        return True
    return False


def _bind_conditions(ctx: dict[str, Any], number: dict[str, Any]):
    """3.2 の順で scope を付ける。戻し値は (確定の欄, 曖昧, 衝突)。"""
    text = ctx["text"]
    block = ctx["by_id"].get(number["block_id"])
    sent = _span_at(ctx["sents"], number["start"], (number["start"], number["end"]))
    clause = _span_at(_clause_spans(text, sent[0], sent[1]), number["start"], sent)
    all_conds = ctx["cand"]["conditions"]
    sent_conds = [c for c in all_conds if sent[0] <= c["start"] < sent[1]]
    article_values: dict[str, set[str]] = {}
    article_texts: dict[str, list[str]] = {}
    for cond in all_conds:
        key = cond["key"]
        article_values.setdefault(key, set()).add(cond["value_norm"])
        texts = article_texts.setdefault(key, [])
        if cond["value_text"] not in texts:
            texts.append(cond["value_text"])
    shared = ctx["shared"]
    shared_ids = {id(c) for cs in shared.values() for c in cs}
    # 3.2-4: 共通の設定は「記事全体でその key の値が 1 つだけ」のときだけ確定する。
    # 別の場所に違う値があれば段 5（曖昧）か P9（食い違い）であり、推測で確定しない。
    shared_unique = {k for k, cs in shared.items()
                     if len({c["value_norm"] for c in cs}) == 1
                     and article_values.get(k) == {cs[0]["value_norm"]}}

    is_table = bool(block and block.get("kind") == "table_row")
    if is_table:
        _rows, header = _table_rows(ctx, block)
        row_ids = {block["id"]} | ({header["id"]} if header else set())
        cell = _cell_at(block, number["start"])
        col = cell["col"] if cell else 0
        head_cell = next((c for c in header["cells"] if c["col"] == col), None) if header else None
        near = [c for c in all_conds
                if (c["block_id"] in row_ids or sent[0] <= c["start"] < sent[1])]
    else:
        row_ids, header, head_cell = set(), None, None
        near = list(sent_conds)

    clauses = _comma_spans(text, sent[0], sent[1])
    cand_numbers = ctx["cand"]["numbers"]
    per_key_sent: dict[str, set[str]] = {}
    for cond in sent_conds:
        per_key_sent.setdefault(cond["key"], set()).add(cond["value_norm"])

    scoped: dict[str, list[tuple[dict, str, int]]] = {}
    unresolved: dict[str, list[dict]] = {}
    for cond in near:
        key = cond["key"]
        scope, rank = "", 0
        if is_table and cond["block_id"] in row_ids:
            if cond["block_id"] == block["id"]:
                if _cell_at(block, cond["start"]) is not None:
                    scope, rank = "explicit", 3
            elif header and head_cell is not None and head_cell["start"] <= cond["start"] <= head_cell["end"]:
                scope, rank = "table_header", 2
        if not scope:
            if clause[0] <= cond["start"] < clause[1]:
                scope, rank = "explicit", 3
            elif len(per_key_sent.get(key, ())) == 1 and not _owned_by_other(text, clauses, cand_numbers, cond, number):
                scope, rank = "explicit", 3
            elif id(cond) in shared_ids:
                scope, rank = "shared", 1
        if scope:
            scoped.setdefault(key, []).append((cond, scope, rank))
        else:
            unresolved.setdefault(key, []).append(cond)

    # 離れた所にある共通の設定も結ぶ（一意でなければ後で曖昧／衝突に回す）。
    for cond in all_conds:
        if id(cond) in shared_ids and not any(c is cond for c in near):
            scoped.setdefault(cond["key"], []).append((cond, "shared", 1))

    conds_out: list[dict[str, Any]] = []
    conflicts: list[dict[str, str]] = []
    ambiguous: dict[str, list[str]] = {}
    for key, entries in scoped.items():
        values: dict[str, list[tuple[dict, str, int]]] = {}
        for entry in entries:
            values.setdefault(entry[0]["value_norm"], []).append(entry)
        if len(values) == 1:
            best = max(entries, key=lambda e: e[2])
            cond = best[0]
            span = align(text, cond["value_text"], cond["start"])
            if span is not None:
                conds_out.append({"key": key, "value_text": cond["value_text"],
                                  "value_norm": cond["value_norm"], "scope": best[1],
                                  "span_start": span[0], "span_end": span[1],
                                  "confidence": cond.get("confidence", "exact")})
            else:
                unresolved.setdefault(key, []).append(cond)
        elif len({e[1] for e in entries}) > 1:
            first = max(entries, key=lambda e: e[2])
            other = next(e for e in entries if e[1] != first[1])
            conflicts.append({"key": key, "value_a": first[0]["value_text"],
                              "value_b": other[0]["value_text"],
                              "scope_a": first[1], "scope_b": other[1]})
        else:
            ambiguous[key] = sorted(values)

    # 共通の設定でも、記事全体に違う値があれば確定させない（P9・段 5）。
    conflict_keys = {c["key"] for c in conflicts}
    kept: list[dict[str, Any]] = []
    for cond in conds_out:
        key = cond["key"]
        if (cond["scope"] == "shared" and key not in conflict_keys
                and len(article_values.get(key, ())) > 1):
            ambiguous.setdefault(key, list(article_texts.get(key, ())))
            continue
        kept.append(cond)
    conds_out = kept

    resolved = {c["key"] for c in conds_out} | conflict_keys
    for key, conds in unresolved.items():
        if key not in resolved:
            ambiguous.setdefault(key, sorted({c["value_text"] for c in conds}))

    # 5: 同じ節に同じ key の値が離れてだけある（結べない）→ 推測しない。
    heading = block.get("heading", "") if block else ""
    for cond in all_conds:
        key = cond["key"]
        if key in resolved or key in shared_unique:
            continue
        if ctx["by_id"].get(cond["block_id"], {}).get("heading", "") != heading:
            continue
        values = ambiguous.setdefault(key, [])
        if cond["value_text"] not in values:
            values.append(cond["value_text"])
    return conds_out, ambiguous, conflicts


def _price_metric(ctx: dict[str, Any], number: dict[str, Any]) -> str:
    """価格の判定に使う指標。同じ数では 1 回だけ引く（税の語ごとに引き直さない）。"""
    memo = ctx.setdefault("_price_metric", {})
    key = id(number)
    if key not in memo:
        memo[key] = _metric_for(ctx, number)[0]
    return memo[key]


def _nearest_price(ctx: dict[str, Any], a: int, b: int, at: int) -> dict[str, Any] | None:
    """範囲 [a, b) の中で、位置 at に最も近い価格の数（無ければ None）。

    価格は通貨の単位を持つ数と、指標が price.amount に決まる数（通貨の印が無い「200 税込」も）。
    助数詞・日付・節番号は価格にしない（「2 年間保証」の 2 に税を付けない）。
    同じ距離なら前にある数を選ぶ（税の語は後ろの価格に付きやすいが、決め打ちはしない）。
    """
    numbers = [n for n in ctx["cand"]["numbers"] if a <= n["start"] < b and _bindable(ctx, n)]
    prices = [n for n in numbers
              if _unit_dim(n["unit"]).startswith("money:") or _price_metric(ctx, n) == "price.amount"]
    if not prices:
        return None

    def distance(n: dict[str, Any]) -> int:
        if n["start"] <= at <= n["end"]:
            return 0
        return min(abs(at - n["start"]), abs(at - n["end"]))

    return min(prices, key=lambda n: (distance(n), n["start"]))


def _price_text_cond(ctx: dict[str, Any], number: dict[str, Any], key: str) -> dict[str, Any] | None:
    """価格の近く（同じ節 → 同じ文）の通貨・税の語を 1 つだけ条件にする。複数あれば確定しない。"""
    text = ctx["text"]
    sent = _span_at(ctx["sents"], number["start"], (number["start"], number["end"]))
    clause = _span_at(_clause_spans(text, sent[0], sent[1]), number["start"], sent)
    pattern = mv.PRICE_PATTERNS.get(key)
    if pattern is None:
        return None
    for a, b in (clause, sent):
        matches = list(pattern.finditer(mq.normalized(text[a:b])))
        if not matches:
            continue
        if len({mv.normalize_condition(key, m.group(0)) for m in matches}) != 1:
            return None
        span = align(text, matches[0].group(0), a)
        if span is None or span[0] >= b:
            return None
        if key == "tax" and _nearest_price(ctx, a, b, span[0]) is not number:
            return None                  # 税の語は同じ節・文で最も近い価格 1 つにだけ付ける
        value_text = text[span[0]:span[1]]
        value_norm = (mv.canonical_unit(value_text) if key == "currency"
                      else mv.normalize_condition(key, value_text))
        return {"key": key, "value_text": value_text, "value_norm": value_norm,
                "scope": "explicit", "span_start": span[0], "span_end": span[1],
                "confidence": "exact" if value_text == matches[0].group(0) else "aligned"}
    return None


def _price_conditions(ctx: dict[str, Any], number: dict[str, Any]) -> list[dict[str, Any]]:
    """price.amount に通貨（単位の記号）と税の条件を付ける（MEASUREMENT 2.3 の price の欄）。"""
    out: list[dict[str, Any]] = []
    raw = number.get("unit", "")
    if raw and _unit_dim(raw).startswith("money:"):
        span_start, span_end = number.get("unit_start"), number.get("unit_end")
        value_text = ctx["text"][span_start:span_end] if span_start is not None else number.get("unit_text", raw)
        out.append({"key": "currency", "value_text": value_text,
                    "value_norm": mv.canonical_unit(raw), "scope": "explicit",
                    "span_start": span_start, "span_end": span_end,
                    "confidence": "exact" if value_text == raw else "aligned"})
    else:
        found = _price_text_cond(ctx, number, "currency")
        if found:
            out.append(found)
    tax = _price_text_cond(ctx, number, "tax")
    if tax:
        out.append(tax)
    return out


def _is_setting_time(ctx: dict[str, Any], number: dict[str, Any]) -> bool:
    """時間の数が、同じ節の設定の語（再試行・間隔・タイムアウト・待機など）に係る設定値か。

    次元が時間（指標の語の無い既定の `time`）のときだけ呼ぶ。仕様（最大 128GB のメモリ）など別の次元は消さない。
    """
    _sent, clause = _span_in(ctx, number["start"], number["end"])
    return bool(_SETTING_WORDS.search(mq.normalized(ctx["text"][clause[0]:clause[1]])))


def analyze(text: str, *, known_names: list[str] | None = None, doc_id: int | None = None) -> dict:
    """S4 + S6: 数値ごとの下書き・曖昧・衝突・予算を返す（LLM なし・外へ通信しない）。

    doc_id は下書きには入れない（保存側で渡す）。条件は S2 の候補だけから作り、
    S6 で原文に揃わない条件・数値は捨てる。価格には製品の仕様を条件として付けない。
    """
    text = str(text or "")
    blocks = mb.parse_blocks(text)
    cand = candidates(blocks, known_names)
    ctx = _context(text, blocks, cand)
    measurements: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    conflicts: list[dict[str, str]] = []
    for number in cand["numbers"]:
        owner = ctx["by_id"].get(number["block_id"], {})
        if _section_number(ctx, number):
            continue                      # 行頭の節番号（「## 3.2」「2.1 ...」）は測定でない（単位つきの仕様値は残す）
        if owner.get("kind") == "caption" and not number["unit"]:
            continue                      # 「表 1」は測定でなく見出しの番号
        if number.get("counter"):
            continue                      # 3 人・2026 年・第 3 章は数える対象で、測定の値でない
        span = align(text, number["value_text"], number["start"])
        if span is None or span != (number["start"], number["end"]):
            continue                      # S6: 数値が原文に揃わなければ捨てる
        metric, metric_text = _metric_for(ctx, number)
        if not metric:
            continue                      # C-1: 2.4 の指標に当たらない数（単位も指標も無い）は測定にしない
        if metric == "time" and _is_setting_time(ctx, number):
            continue                      # 再試行・間隔・タイムアウトなど、決めた値の時間は測った値でない
        conds, amb, conf = _bind_conditions(ctx, number)
        if metric in mv.SPEC_METRICS:     # 製品の仕様の測定に、llm_perf の測定の条件を付けない
            conds, amb, conf = [], {}, []
        elif metric == "price.amount":    # 2.3: 価格に製品の仕様を付けない
            conds = [c for c in conds if c["key"] in _PRICE_KEYS]
            amb = {k: v for k, v in amb.items() if k in _PRICE_KEYS}
            conf = [c for c in conf if c["key"] in _PRICE_KEYS]
            for cond in _price_conditions(ctx, number):
                if cond["key"] not in {c["key"] for c in conds}:
                    conds.append(cond)
        subject = _subject_hit(ctx, number)
        foreign = _foreign_name(ctx, subject, number)
        draft = {
            "subject_text": subject["text"] if subject else "",
            "foreign_owner": bool(foreign), "foreign_name": foreign,      # subject と数値の間に別の固有名が挟まる（結ばない。保存はしない）
            "subject_start": subject["start"] if subject else None, "subject_end": subject["end"] if subject else None,      # 物に結ぶときの前後の確かめ用（保存はしない）
            "metric_id": metric, "metric_text": metric_text,
            "value": number["value"],
            "value_min": number.get("value_min"), "value_max": number.get("value_max"),
            "value_text": number["value_text"],
            "unit": mv.canonical_unit(number["unit"]), "unit_text": number["unit_text"],
            "span_start": number["start"], "span_end": number["end"],
            "block_id": number["block_id"],
            "stat": "approx" if number.get("approx") else "unknown",
            "method": "unknown", "scenario": "unknown",
            "conds": conds, "extractor": "rule:c3", "confidence": "exact",
        }
        if conf:
            for entry in conf:
                entry["measurement_index"] = len(measurements)
            draft["conflicts"] = conf       # 保存側が MeasurementConflict へ写す
            conflicts.extend(conf)
        measurements.append(draft)
        if amb:
            ambiguous.append({"value_text": number["value_text"],
                              "span_start": number["start"], "span_end": number["end"],
                              "keys": {k: sorted(v) for k, v in amb.items()}})
    return {"measurements": measurements, "ambiguous": ambiguous,
            "conflicts": conflicts, "budget": budget(len(ambiguous))}
