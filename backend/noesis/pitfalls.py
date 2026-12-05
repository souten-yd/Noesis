"""つまずきの台帳（掲示板の段 2。設計: ControlDeck の docs/PLAN-board-and-skills.md 3.2・6.4 と Noesis の docs/PLAN-board.md）。

**2 層**:
- 生の記録 = 掲示板の kind=stumble の書き込み（追記だけ・書き換えない・複製と突き合わせは板と同じ経路）。1 件 = 出来事 1 つ（`event`: occurred｜resolved）。
- 整理の層 = 同じ指紋（`fingerprint`）の出来事を束ねた 1 件。「症状・原因・効いた直し（コミット・PR）・再発の回数」。**別の表を持たず、生の記録から畳んで作る**
  （メモリに持ち、新しい書き込みだけ足す。QNAP の読み書き最小のため、整理の結果は保存しない・読むときも新しい行だけを読む）。
  機械的な束ね（指紋の一致）で足りるので LLM は使わない。似た症状（文の語の重なり）は「似ている候補」として別に出す（確定しない）。

書き込みの形（`body`）:
- occurred: fingerprint・source（gate｜test｜user_correction｜post_merge_fix｜agent）・symptom（正規化した文・短く）・etype（誤りの型）・files（場所・最大 8）・at（出来事の時刻 ISO）・work_id（任意）。
- resolved: fingerprint・fix（commit・pr の少なくとも 1 つ、または how）・cause（原因・任意）・at。refs に pr#番号・commit:ハッシュ（ID だけ。本文・URL は書けない）。
書き込みの関所（秘密・守る資料・指示らしい文）は板のものを通る（board.validate）。ここは形の検査だけ。

再発の数え方（ControlDeck の dev-metrics と同じ決め）: 出来事を 30 分以内の連続を 1 つの「回」にまとめ、最初の回を除いた回数 = `repeats`。直し（resolved）の後の回 = `after_fix`（直したのにまた出た）。
"""
from __future__ import annotations

import re
import threading
from collections import Counter

from sqlalchemy import select

from noesis import db as news_db
from noesis.db import BoardPost

EVENTS = ("occurred", "resolved")
SOURCES = ("gate", "test", "user_correction", "post_merge_fix", "agent")
EPISODE_GAP = 1800.0      # この秒数以内の出来事は同じ「回」
FP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{5,63}$")
SYMPTOM_MAX = 300
FILES_MAX = 8
KEEP_OCC = 400            # 1 件あたり持つ出来事の時刻の数（古いものは捨てる＝メモリの上限）
MAX_GROUPS = 20000
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[ぁ-んァ-ヶ一-龥]{2,}")

_lock = threading.Lock()
_state: dict = {"last_id": 0, "groups": {}}


def require(body: dict) -> str:
    """形の検査。足りない欄の名前（足りていれば空）。board.validate の stumble から呼ばれる。"""
    fp = str(body.get("fingerprint") or "")
    if not FP_RE.match(fp):
        return "fingerprint（6〜64 文字の英数字・._:-）"
    ev = body.get("event", "occurred")
    if ev not in EVENTS:
        return "event（occurred か resolved）"
    if ev == "occurred":
        if body.get("source") not in SOURCES:
            return f"source（{'・'.join(SOURCES)}）"
        if not str(body.get("symptom") or "").strip():
            return "symptom（正規化した症状の文）"
        files = body.get("files")
        if files is not None and (not isinstance(files, list) or any(not isinstance(f, str) for f in files)):
            return "files（文字列の一覧）"
    else:
        fix = body.get("fix")
        if not isinstance(fix, dict) or not any(str(fix.get(k) or "").strip() for k in ("commit", "pr", "how")):
            return "fix（commit・pr・how のどれか）"
    at = body.get("at")
    if at is not None and not _epoch(at):
        return "at（出来事の時刻。ISO 8601 の UTC）"
    return ""


def _epoch(value) -> float:
    from noesis.board import epoch_of

    return epoch_of(str(value)) if value else 0.0


def _group(fp: str) -> dict:
    return {"fp": fp, "symptom": "", "etype": "", "sources": Counter(), "files": Counter(), "works": set(), "machines": set(), "occ": [], "count": 0,
            "first_at": "", "last_at": "", "resolutions": []}


def _fold(groups: dict, p: dict) -> None:
    """生の記録 1 件を整理の層へ足す（足すだけ・順序に依らない形にする）。"""
    b = p["body"]
    fp = str(b.get("fingerprint") or "")
    if not fp or (fp not in groups and len(groups) >= MAX_GROUPS):
        return
    g = groups.setdefault(fp, _group(fp))
    at_iso = str(b.get("at") or p["at"])
    ts = _epoch(at_iso) or _epoch(p["at"])
    if b.get("event", "occurred") == "resolved":
        fix = {k: str(v)[:120] for k, v in (b.get("fix") or {}).items() if k in ("commit", "pr", "how") and v}
        g["resolutions"].append({"at": at_iso, "ts": ts, "fix": fix, "cause": str(b.get("cause") or "")[:300], "machine": p["machine"], "post": p["id"]})
        g["resolutions"].sort(key=lambda r: r["ts"])
        del g["resolutions"][:-20]
        return
    g["count"] += 1
    if not g["symptom"]:
        g["symptom"] = str(b.get("symptom") or "")[:SYMPTOM_MAX]
        g["etype"] = str(b.get("etype") or "")[:60]
    g["sources"][str(b.get("source") or "agent")] += 1
    for f in (b.get("files") or [])[:FILES_MAX]:
        g["files"][str(f)[:160]] += 1
    if b.get("work_id"):
        g["works"].add(str(b["work_id"])[:40])
    g["machines"].add(p["machine"])
    g["occ"].append(ts)
    g["occ"].sort()
    del g["occ"][:-KEEP_OCC]
    if not g["first_at"] or at_iso < g["first_at"]:
        g["first_at"] = at_iso
    if at_iso > g["last_at"]:
        g["last_at"] = at_iso


def _episodes(times: list[float]) -> list[float]:
    """30 分以内の連続を 1 つにまとめた各「回」の開始時刻。"""
    out: list[float] = []
    last = None
    for t in sorted(times):
        if last is None or t - last > EPISODE_GAP:
            out.append(t)
        last = t
    return out


def _view(g: dict, *, brief: bool = False) -> dict:
    eps = _episodes(g["occ"])
    res = g["resolutions"]
    last_fix = res[-1] if res else None
    after_fix = sum(1 for t in eps if last_fix and t > last_fix["ts"] + 1) if last_fix else 0
    after_any = sum(1 for t in eps if any(t > r["ts"] + 1 for r in res)) if res else 0
    top_files = [f for f, _ in g["files"].most_common(3 if brief else FILES_MAX)]
    out = {"fingerprint": g["fp"], "symptom": g["symptom"], "etype": g["etype"], "count": g["count"], "episodes": len(eps), "repeats": max(0, len(eps) - 1), "after_fix": after_any,
           "status": "resolved" if res and after_fix == 0 else ("reopened" if res else "open"), "files": top_files, "first_at": g["first_at"], "last_at": g["last_at"],
           "fix": ({"commit": last_fix["fix"].get("commit", ""), "pr": last_fix["fix"].get("pr", ""), "how": last_fix["fix"].get("how", ""), "cause": last_fix["cause"], "at": last_fix["at"]} if last_fix else None),
           "trust": "untrusted_material"}
    if not brief:
        out.update({"sources": dict(g["sources"]), "works": sorted(g["works"])[:10], "machines": sorted(g["machines"]), "resolutions": len(res)})
    return out


def _rows_after(db, after: int) -> list[dict]:
    from noesis.board import _post_row

    q = select(BoardPost).where(BoardPost.id > after, BoardPost.kind == "stumble", BoardPost.quarantined == 0).order_by(BoardPost.id)
    return [_post_row(p) for p in db.scalars(q)]


def refresh() -> dict:
    """新しい生の記録だけを読んで整理の層を更新する。groups を返す。"""
    with _lock:
        with news_db.session() as db:
            rows = _rows_after(db, _state["last_id"])
            if rows:
                for r in rows:
                    _fold(_state["groups"], r)
                _state["last_id"] = max(int(r["id"]) for r in rows)
            else:
                # 突き合わせで古い番号の行が後から入ったとき（複製）に取りこぼさないよう、番号の最大が戻っていたら作り直す
                top = db.scalar(select(BoardPost.id).where(BoardPost.kind == "stumble").order_by(BoardPost.id.desc()).limit(1)) or 0
                if top < _state["last_id"]:
                    _state.update({"last_id": 0, "groups": {}})
        return _state["groups"]


def forget() -> None:
    with _lock:
        _state.update({"last_id": 0, "groups": {}})


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text or "")}


def overview(sort: str = "repeats", status: str = "", limit: int = 100) -> dict:
    """画面用の一覧。sort: repeats（再発の多い順）｜recent｜count。"""
    groups = refresh()
    items = [_view(g) for g in groups.values()]
    if status in ("open", "resolved", "reopened"):
        items = [i for i in items if i["status"] == status]
    key = {"recent": lambda i: i["last_at"], "count": lambda i: i["count"]}.get(sort, lambda i: (i["after_fix"], i["repeats"], i["count"]))
    items.sort(key=key, reverse=True)
    allv = [_view(g, brief=True) for g in groups.values()]
    totals = {"pitfalls": len(allv), "occurrences": sum(i["count"] for i in allv), "episodes": sum(i["episodes"] for i in allv), "repeats": sum(i["repeats"] for i in allv),
              "after_fix": sum(i["after_fix"] for i in allv), "unresolved": sum(1 for i in allv if i["status"] != "resolved"), "resolved": sum(1 for i in allv if i["status"] == "resolved")}
    return {"items": items[: max(1, min(int(limit), 500))], "totals": totals}


def find(fingerprints: list[str] | None = None, files: list[str] | None = None, text: str = "", limit: int = 5) -> dict:
    """仕事を始める前・関門の不合格のときに引く。同じ指紋 > 同じファイル > 似た症状の順。直し方（fix）つきを先に。"""
    groups = refresh()
    fps = {f for f in (fingerprints or []) if f}
    fset = {f.strip() for f in (files or []) if f.strip()}
    want = _tokens(text)
    scored: list[tuple[float, str, dict]] = []
    for g in groups.values():
        score, why = 0.0, ""
        if g["fp"] in fps:
            score, why = 100.0, "same_fingerprint"
        else:
            hit = fset & set(g["files"])
            if hit:
                score, why = 40.0 + 5 * len(hit), "same_file"
            elif want:
                have = _tokens(g["symptom"])
                if have:
                    j = len(want & have) / len(want | have)
                    if j >= 0.4:
                        score, why = 20.0 * j, "similar_text"
        if score:
            if g["resolutions"]:
                score += 3
            scored.append((score + min(g["count"], 20) / 100, why, g))
    scored.sort(key=lambda x: x[0], reverse=True)
    n = max(1, min(int(limit), 20))
    return {"pitfalls": [{**_view(g, brief=True), "match": why} for _, why, g in scored[:n]], "total_matched": len(scored), "pitfall_total": len(groups)}
