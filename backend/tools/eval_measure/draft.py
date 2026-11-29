"""draft: 選んだ記事ごとに OpenAI 互換の LLM へ「原文に書かれている測定を全部」書かせ、下書き（draft.jsonl）にする。

接続は環境変数だけで受け取る（鍵は出力・ログ・例外に出さない）:
  EVAL_MEASURE_LLM_URL    ベース URL（例 http://host:port/v1。/chat/completions を足して呼ぶ）
  EVAL_MEASURE_LLM_MODEL  モデル名
  EVAL_MEASURE_LLM_KEY    鍵（任意。Authorization: Bearer）
取り出しの処理（measure_extract）の出力は渡さない・見ない（道具に有利な測り方を避ける）。
LLM には原文の引用（quote）を書かせ、位置は道具が原文で照合して決める。LLM に文字数を数えさせない。
照合できない項目には span_ok=false を付ける（捨てない。人が見る）。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Callable

from qnapnewshub import measure_vocab as mv

from .common import locate, read_jsonl, write_jsonl

METRIC_IDS = sorted({*mv.METRIC_RULES, "time", "power", "frequency", "percent"})
COND_KEYS = sorted({k for d in mv.DOMAINS.values() for k in d})
MAX_BODY_CHARS = 24000
TIMEOUT = 300

SYSTEM = (
    "あなたは記事から数値の測定を漏れなく書き出す注釈者です。出力は JSON オブジェクト 1 つだけ（前後の文章・コードブロック禁止）。"
)

PROMPT = """次の記事の本文に書かれている「測定」を全部書き出してください。測定とは、1 つの数値（値）と、その対象・指標・単位・条件の組です。
対象はベンチマーク（tok/s・prefill・decode・TTFT・スコア）、価格（円・ドル・$）、仕様（GB・W・GHz など）です。本文中の数値が全部測定とは限りません（人数・日付・章番号・型番の数字は除く）。

決まり:
- 原文に書かれていないことは書かない。条件（conditions）は、その数値に対して原文に明示されている・同じ表の見出しや節の共通設定として書かれているものだけ。推測で埋めない。書かれていなければ空の配列。
- 値・単位・条件の文字列は原文の表記のまま写す（value_text・unit_text・conditions[].value_text）。
- quote は、その値を含む原文の連続した引用（20〜80 文字。一字一句そのまま。要約・言い換え禁止）。条件の quote も、その条件の語を含む原文の連続した引用。
- 同じ値が別の条件・別の指標で出てきたら別の測定として全部書く。
- metric_id は次のどれか: {metric_ids}。当てはまらなければ空文字。
- conditions[].key は次のどれか: {cond_keys}。
- stat は single・mean・median・max・min・p50・p95・p99・stddev・approx・unknown。method は measured・estimated・claimed・unknown。scenario は single_user・concurrent・offline・server・unknown。

出力の形:
{{"measurements":[{{"subject":"測られた物の原文の表記","metric_id":"","metric_text":"原文の指標の語","value":数,"value_text":"原文の数の表記","unit_text":"原文の単位","unit":"単位","quote":"原文の引用","stat":"unknown","method":"unknown","scenario":"unknown","conditions":[{{"key":"","value_text":"","quote":""}}]}}]}}

記事の題: {title}

本文:
{body}
"""


class LlmError(RuntimeError):
    pass


def env_config() -> dict:
    """環境変数から接続の設定を読む。足りなければ ValueError（鍵の値は含めない）。"""
    url, model = os.environ.get("EVAL_MEASURE_LLM_URL", "").strip(), os.environ.get("EVAL_MEASURE_LLM_MODEL", "").strip()
    if not url or not model:
        raise ValueError("環境変数 EVAL_MEASURE_LLM_URL と EVAL_MEASURE_LLM_MODEL が要ります（鍵は EVAL_MEASURE_LLM_KEY）")
    return {"url": url.rstrip("/"), "model": model, "key": os.environ.get("EVAL_MEASURE_LLM_KEY", "")}


def make_chat(cfg: dict, timeout: int = TIMEOUT) -> Callable[[list[dict]], str]:
    """urllib の chat/completions。鍵はヘッダにだけ置き、エラーの文面に入れない。"""
    endpoint = cfg["url"] + "/chat/completions"

    def chat(messages: list[dict]) -> str:
        payload = json.dumps({"model": cfg["model"], "messages": messages, "temperature": 0}).encode()
        headers = {"Content-Type": "application/json"}
        if cfg.get("key"):
            headers["Authorization"] = "Bearer " + cfg["key"]
        req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 利用者が環境変数で指す LLM
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise LlmError(f"LLM が HTTP {exc.code} を返しました") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise LlmError(f"LLM に接続できません（{type(exc).__name__}）") from None
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise LlmError("LLM の返事の形が想定と違います") from None

    return chat


def parse_json(text: str) -> dict:
    """返事から JSON のオブジェクトを取り出す（コードブロック・前後の文章・思考の囲みを許す）。"""
    s = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        a, b = s.find("{"), s.rfind("}")
        if a < 0 or b <= a:
            raise ValueError("JSON が見つかりません") from None
        obj = json.loads(s[a:b + 1])
    if not isinstance(obj, dict):
        raise ValueError("JSON のオブジェクトではありません")
    return obj


def _num(value: object) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def ground(body: str, raw: dict) -> dict:
    """LLM の 1 項目を原文で照合して位置を付ける。照合できなければ span_ok=false（項目は捨てない）。"""
    vtext = str(raw.get("value_text") or "").strip()
    span, ambiguous = locate(body, vtext, str(raw.get("quote") or ""))
    value = _num(raw.get("value"))
    if value is None:
        value = _num(vtext)
    unit_text = str(raw.get("unit_text") or raw.get("unit") or "").strip()
    item = {
        "subject_text": str(raw.get("subject") or ""), "metric_id": str(raw.get("metric_id") or ""),
        "metric_text": str(raw.get("metric_text") or ""), "value": value, "value_text": vtext,
        "unit": mv.canonical_unit(raw.get("unit") or unit_text), "unit_text": unit_text,
        "stat": str(raw.get("stat") or "unknown"), "method": str(raw.get("method") or "unknown"),
        "scenario": str(raw.get("scenario") or "unknown"),
        "span_start": span[0] if span else None, "span_end": span[1] if span else None,
        "span_ok": span is not None and value is not None, "span_ambiguous": ambiguous, "conds": [],
    }
    for c in raw.get("conditions") or []:
        if not isinstance(c, dict):
            continue
        ctext = str(c.get("value_text") or "").strip()
        cspan, cambig = locate(body, ctext, str(c.get("quote") or ""), near=span[0] if span else None)
        item["conds"].append({"key": str(c.get("key") or ""), "value_text": ctext,
                              "span_start": cspan[0] if cspan else None, "span_end": cspan[1] if cspan else None,
                              "span_ok": cspan is not None, "span_ambiguous": cambig})
    return item


def draft_one(sample: dict, chat: Callable[[list[dict]], str]) -> dict:
    body = sample["body"]
    prompt = PROMPT.format(metric_ids="・".join(METRIC_IDS), cond_keys="・".join(COND_KEYS),
                           title=sample.get("title", ""), body=body[:MAX_BODY_CHARS])
    rec = {"article_id": sample["article_id"], "body_hash": sample["body_hash"],
           "truncated": len(body) > MAX_BODY_CHARS, "measurements": [], "error": ""}
    try:
        obj = parse_json(chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]))
        items = obj.get("measurements")
        if not isinstance(items, list):
            raise ValueError("measurements が配列ではありません")
        rec["measurements"] = [ground(body, r) for r in items if isinstance(r, dict)]
    except (LlmError, ValueError) as exc:
        rec["error"] = str(exc)
    return rec


def run(sample_path, out_path, chat: Callable[[list[dict]], str], limit: int = 0) -> dict:
    """出力にある記事は飛ばして続きから書く（追記）。失敗した記事は error を持つ行で残し、次回は再試行する。"""
    from pathlib import Path

    samples = read_jsonl(sample_path)
    if limit:
        samples = samples[:limit]
    done: set[int] = set()
    if Path(out_path).expanduser().is_file():
        done = {r["article_id"] for r in read_jsonl(out_path) if not r.get("error")}
        keep = [r for r in read_jsonl(out_path) if not r.get("error")]
        write_jsonl(out_path, keep)             # 失敗行は捨てて再試行
    stats = {"articles": 0, "skipped": 0, "errors": 0, "items": 0, "span_ng": 0}
    for s in samples:
        if s["article_id"] in done:
            stats["skipped"] += 1
            continue
        rec = draft_one(s, chat)
        write_jsonl(out_path, [rec], append=True)
        stats["articles"] += 1
        stats["errors"] += bool(rec["error"])
        stats["items"] += len(rec["measurements"])
        stats["span_ng"] += sum(1 for m in rec["measurements"] if not m["span_ok"])
    return stats
