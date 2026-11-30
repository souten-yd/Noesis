"""QNAP のベンチマーク（QnapAssistant の /api/remote/bench*・/api/remote/models*）を推論 PC の Noesis から操作する。

2026-11-30 利用者「ベンチマークは LAN から QNAP を操作できるようになってるか？」「LAN 内だけだし鍵なしでもいい」。
- 口は token 不要（QNAP 側が LAN の私的アドレスだけ・遠隔のスイッチで閉じる）。**ペアリングしていなくても住所だけで測れる**。住所はペアリング済みならその URL、
  無ければ `set_address` で入れたもの（state.json の bench_url）。更新・負荷・書き出しは token のまま（qnap_machine.py）。
- 出口は egress.lan_sync_client（LAN の関所）だけ。通信・状態の保存は qnap_machine の `_state`・`_save_state` を再利用する。
- 記事は Noesis の公開のニュース（news_items。user_id が空のもの）から選んで渡す。**守る資料（knowledge の金庫）は触らない**（このモジュールは knowledge を import しない）。
- 結果の記録は QNAP が持つ（最大 50 件）。Noesis は一覧を読んで比べる表にするだけで、写しを持たない。
"""
from __future__ import annotations

import re

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from qnapnewshub import egress, qnap_machine
from qnapnewshub.db import NewsItem
from qnapnewshub.peer import PeerError, normalize_url

MAX_ARTICLES = 8
ARTICLE_CHARS = 1500
KINDS = ("short", "summary", "translate", "keywords")
_HF = re.compile(r"^https://(huggingface\.co|hf\.co)/", re.I)
_SHA = re.compile(r"^[0-9a-fA-F]{64}$")
_ALLOWED_SETTINGS = {"threads": int, "threads_batch": int, "context": int, "batch": int, "ubatch": int, "prompt_cache": bool, "cache_reuse": int, "cache_ram": int,
                     "device": str, "gpu_layers": str, "thinking": bool, "spec_draft_model": str, "spec_draft_n_max": int}


def base() -> str:
    st = qnap_machine._state()  # noqa: SLF001 - 同じ state.json を使う（再発明しない）
    url = st.get("url") or st.get("bench_url") or ""
    if not url:
        raise PeerError("QNAP の住所がありません。住所を入れてください", 409)
    return url


def set_address(url: str) -> dict:
    qnap_machine._save_state({"bench_url": normalize_url(url)})  # noqa: SLF001
    return {"address": base()}


def _call(method: str, path: str, *, json_body: dict | None = None, timeout: float = 20.0):
    b = base()
    try:
        with egress.lan_sync_client(base_url=b, timeout=timeout, headers={"User-Agent": "Noesis-qnap-bench/1"}) as http:
            r = http.request(method, path, json=json_body)
    except egress.EgressRejected as exc:
        raise PeerError(f"QNAP へは接続しませんでした（{exc}）", 502) from None
    except httpx.HTTPError as exc:
        raise PeerError(f"QNAP につながりません（{type(exc).__name__}）。住所と、QnapAssistant（v0.7.0 以降）が動いているかを確かめてください", 502) from None
    if r.status_code >= 400:
        text = r.text.strip()[:200]
        if r.status_code == 403 and "disabled" in text:
            raise PeerError(qnap_machine.DISABLED_MESSAGE, 403)
        if r.status_code == 404:
            raise PeerError("QNAP の QnapAssistant にベンチマークの口がありません（v0.7.0 以降へ更新してください）", 404)
        raise PeerError(f"QNAP が {r.status_code} を返しました: {text}", r.status_code if r.status_code in (400, 403, 409) else 502)
    try:
        return r.json()
    except ValueError:
        raise PeerError("QNAP の応答の形が正しくありません", 502) from None


def overview() -> dict:
    """住所・モデルの一覧・過去の結果（新しい順）・流している最中のもの。"""
    runs = _call("GET", "/api/remote/bench?limit=30")
    models = _call("GET", "/api/remote/models")
    return {"address": base(), "paired": qnap_machine.paired(), "models": models if isinstance(models, list) else [], "runs": runs.get("runs") or [], "running": runs.get("running")}


def get_run(run_id: str) -> dict:
    if not re.fullmatch(r"b[0-9a-f]{12}", run_id or ""):
        raise PeerError("結果の番号の形が正しくありません", 400)
    return _call("GET", f"/api/remote/bench/{run_id}")


def cancel(run_id: str) -> dict:
    if not re.fullmatch(r"b[0-9a-f]{12}", run_id or ""):
        raise PeerError("結果の番号の形が正しくありません", 400)
    return _call("DELETE", f"/api/remote/bench/{run_id}")


def _is_english(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) > 0.9


def pick_articles(db: Session, n: int, *, english: bool | None = None) -> list[dict]:
    """公開のニュース（news_items・user_id が空・抜粋あり）から新しい順に n 件。english=True なら英語だけ。"""
    n = max(0, min(int(n), MAX_ARTICLES))
    if not n:
        return []
    rows = db.execute(select(NewsItem).where(NewsItem.user_id.is_(None), NewsItem.dup_of.is_(None), NewsItem.summary != "").order_by(NewsItem.published_at.desc()).limit(200)).scalars()
    out: list[dict] = []
    for it in rows:
        text = (it.summary or "").strip()[:ARTICLE_CHARS]
        if len(text) < 80:
            continue
        if english is not None and _is_english(it.title + text) != english:
            continue
        out.append({"id": str(it.id), "title": it.title[:200], "text": text})
        if len(out) >= n:
            break
    return out


def build_tasks(db: Session, sets: list[str], articles: int) -> list[dict]:
    sets = [s for s in sets if s in KINDS]
    if not sets:
        raise PeerError("仕事の組を 1 つ以上選んでください", 400)
    tasks: list[dict] = []
    if "short" in sets:
        tasks.append({"kind": "short", "id": "short"})
    arts = pick_articles(db, articles)
    for kind in ("summary", "keywords"):
        if kind in sets:
            tasks += [{"kind": kind, "id": f"{kind}-{a['id']}", "title": a["title"], "text": a["text"]} for a in arts]
    if "translate" in sets:
        en = pick_articles(db, articles, english=True)
        if not en:
            raise PeerError("英語のニュースがまだありません（翻訳の仕事を外してください）", 409)
        tasks += [{"kind": "translate", "id": f"translate-{a['id']}", "title": a["title"], "text": a["text"], "max_tokens": 400} for a in en]
    if articles > 0 and len(tasks) == (1 if "short" in sets else 0):
        raise PeerError("記事がまだありません。ニュースを取得してから測ってください", 409)
    return tasks


def clean_settings(raw: dict) -> dict:
    out: dict = {}
    for k, v in (raw or {}).items():
        t = _ALLOWED_SETTINGS.get(k)
        if t is None or v is None or v == "":
            continue
        if t is bool:
            out[k] = bool(v)
        elif t is int:
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                raise PeerError(f"設定 {k} は数で入れてください", 400) from None
        else:
            out[k] = str(v)[:120]
    return out


def start(db: Session, *, model: str, settings: dict, sets: list[str], articles: int, label: str) -> dict:
    body = {"label": (label or "")[:80], "settings": clean_settings(settings), "tasks": build_tasks(db, sets, articles)}
    if model:
        body["model"] = model
    return _call("POST", "/api/remote/bench", json_body=body, timeout=30.0)


def download(url: str, filename: str, sha256: str) -> dict:
    if not _HF.match((url or "").strip()):
        raise PeerError("取得できるのは https://huggingface.co/ の URL だけです", 400)
    if not _SHA.match((sha256 or "").strip()):
        raise PeerError("SHA-256（64 桁の 16 進）が要ります", 400)
    name = (filename or "").strip()
    if not name or "/" in name or not name.lower().endswith(".gguf"):
        raise PeerError("ファイル名は .gguf の名前だけにしてください", 400)
    return _call("POST", "/api/remote/models/download", json_body={"url": url.strip(), "filename": name, "sha256": sha256.strip()}, timeout=30.0)


def download_status() -> dict:
    return _call("GET", "/api/remote/models/download")


def compare_rows(runs: list[dict]) -> list[dict]:
    """過去の結果を比べる表の行（新しい順）。仕事の種類ごとの平均の生成 tok/s は summary にだけある全体の値を使う。"""
    rows = []
    for r in runs:
        s = r.get("summary") or {}
        rows.append({"id": r.get("id"), "label": r.get("label", ""), "model": r.get("model", ""), "device": r.get("device", ""), "status": r.get("status", ""),
                     "prompt_tps": s.get("prompt_tps"), "gen_tps": s.get("gen_tps"), "seconds": s.get("seconds"), "temp_max_c": s.get("temp_max_c"),
                     "rss": s.get("server_rss_peak_bytes"), "settings": r.get("effective") or {}, "started_at": r.get("started_at")})
    return rows


