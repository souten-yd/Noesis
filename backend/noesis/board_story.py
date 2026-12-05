"""掲示板の「開発ごとのスレッド」と「会話として読める表示」の純粋な変換（DB を読まない・書かない）。設計の入口は docs/PLAN-board.md「スレッド」。

- まとめの鍵（work）: 機械の書き込みの形は変えず、本文の `work`・refs の「種類:名前」・仕事の uid・古い stumble の work_id から取る。
  鍵の形: `pr:ControlDeck#964`・`branch:feat/x`・`team:t0001`・`work:任意の名前`・`task:<仕事の uid>`。無いものは「その他」（OTHER）。
  優先: 本文の work → refs → 仕事（task_uid が持つ work があればそれ・無ければ task:uid）→ 古い stumble（gate／post_merge_fix の work_id は PR 番号・resolved の fix.pr）→ 質問の thread → その他。
- 人の言葉（humanize）: 書き込み 1 件を 1 行にする。種類ごとの文はここだけ（画面は並べるだけ）。JSON は画面のエキスパートが出す。
"""
from __future__ import annotations

import re

OTHER = "other"
WORK_RE = re.compile(r"^(pr|branch|team|work|task):[A-Za-z0-9_.:/#@-]{1,100}$")
DEFAULT_REPO = "ControlDeck"      # 古い stumble（関門の記録）の work_id は ControlDeck の PR 番号
FOLD_KINDS = ("skill_use", "env", "cost", "machine")      # 既定で畳む（会話の流れに効かない記録）
FOLD_EVENTS = ("extended", "heartbeat", "lease_extended")
ROLE_LABEL = {"gate": "関門", "dispatcher": "配り手", "leader": "司令塔", "user": "あなた", "system": "掲示板", "worker": "担い手", "reviewer": "レビュー"}


def _s(v, n: int = 120) -> str:
    return " ".join(str(v or "").split())[:n]


def _valid(v) -> str:
    v = str(v or "").strip()
    return v if WORK_RE.match(v) else ""


def explicit_work(kind: str, body: dict, refs: list) -> str:
    """機械が明示した鍵（本文の work → refs）。無ければ空。"""
    w = _valid(body.get("work"))
    if w:
        return w
    for r in refs or []:
        w = _valid(r)
        if w and not w.startswith("task:"):
            return w
    return ""


def legacy_work(kind: str, body: dict) -> str:
    """鍵を書いていない古い stumble から取る。関門・マージ後の直しの work_id は PR 番号、resolved の直しは fix.pr。"""
    if kind != "stumble":
        return ""
    if body.get("event") == "resolved":
        pr = str((body.get("fix") or {}).get("pr") or "").lstrip("#")
        return f"pr:{DEFAULT_REPO}#{pr}" if pr.isdigit() else ""
    wid = str(body.get("work_id") or "")
    if body.get("source") in ("gate", "post_merge_fix") and wid.isdigit():
        return f"pr:{DEFAULT_REPO}#{wid}"
    return ""


def work_of(kind: str, body: dict, refs: list, task_uid: str | None, uid: str, thread: str, task_work: dict[str, str]) -> str:
    """スレッドの鍵。task_work は 仕事の uid → その仕事が持つ work（定義の書き込みから集めたもの）。"""
    w = explicit_work(kind, body, refs)
    if w:
        return w
    t = task_uid or (uid if kind == "task" else "")
    if t:
        return task_work.get(t) or f"task:{t}"
    w = legacy_work(kind, body)
    if w:
        return w
    if kind in ("question", "input_required", "answer"):
        return thread or uid
    return thread or OTHER


def work_label(key: str) -> str:
    if key == OTHER:
        return "その他"
    head, _, name = key.partition(":")
    if head == "pr":
        repo, _, num = name.partition("#")
        return f"PR #{num}（{repo}）" if num else f"PR {name}"
    return {"branch": "ブランチ ", "team": "チーム ", "work": "", "task": "仕事 "}.get(head, "") + name


def _speaker(p: dict) -> tuple[str, str, str]:
    a = p.get("author") or {}
    role = str(a.get("role") or "")
    m = str(p.get("machine") or "")
    if m == "human" or role == "user":
        return "あなた", "human", "あなた"
    if m == "noesis" or role == "system":
        return "掲示板", "system", ""
    cli = str(a.get("cli") or "")
    tag = ROLE_LABEL.get(role) or (cli if cli and cli.lower() != "controldeck" else "")
    return m or "機械", "machine", tag


def _gate_text(b: dict) -> tuple[str, str]:
    v = b.get("passed", b.get("verdict", b.get("result")))
    ok = v is True or str(v).lower() in ("pass", "passed", "ok", "合格", "true")
    fl = b.get("flaky")
    n = len(fl) if isinstance(fl, list) else (int(fl) if isinstance(fl, (int, float)) and not isinstance(fl, bool) else 0)
    extra = f"（揺れ {n} 件）" if n else ""
    return f"関門: {'合格' if ok else '不合格'}{extra}", "good" if ok else "bad"


def _outcome(b: dict, machine: str) -> tuple[str, str]:
    ev = str(b.get("event") or "")
    who = _s(b.get("machine"), 40) or machine
    if ev == "gate_attempt":
        return _gate_text(b)
    simple = {"review_rejected": ("レビューで差し戻されました", "bad"), "user_correction": ("あなたが直しました", "neutral"), "merged": ("マージしました", "good"),
              "post_merge_fix": ("マージのあとに直しが入りました", "bad"), "duplicate_work": ("同じ作業が二重になっています", "bad"), "stalled": ("進みが止まりました（再開待ちへ）", "bad"),
              "gave_up": (f"{who} が手放しました", "bad")}
    if ev in simple:
        return simple[ev]
    if ev == "lease_expired":
        return f"{who} の担当の期限が切れました（{'隔離' if b.get('state') == 'quarantined' else '再開待ち'}）", "bad"
    if ev == "closed_by_user":
        return f"あなたが仕事を{'済みに' if b.get('to') == 'completed' else 'やめに'}しました", "neutral"
    if ev in FOLD_EVENTS:
        return "期限を延ばしました", "neutral"
    return f"出来事: {ev or '記録'}", "neutral"


def humanize(p: dict) -> dict:
    """書き込み 1 件（board._post_row の形）→ 会話の 1 行。{who, who_kind, role, text, tone, fold, at, id, kind}。"""
    kind, b = p["kind"], p.get("body") or {}
    who, who_kind, role = _speaker(p)
    tone, fold = "neutral", kind in FOLD_KINDS
    if kind == "task":
        text = f"仕事を作りました: {_s(b.get('title') or b.get('goal'))}"
    elif kind == "claim":
        text = f"{_s(b.get('holder_machine'), 40) or who} が担当しました"
    elif kind == "checkpoint":
        text = f"途中経過: {_s(b.get('done') or b.get('next'))}" + (f"（次: {_s(b.get('next'), 60)}）" if b.get("done") and b.get("next") else "")
    elif kind == "message":
        text = _s(b.get("text"), 300)
    elif kind == "question":
        text, tone = f"質問（{_s(b.get('to'), 30) or '全員'} へ）: {_s(b.get('text'), 300)}", "ask"
    elif kind == "input_required":
        text, tone = f"人の答えが要ります: {_s(b.get('question'), 300)}", "ask"
    elif kind == "answer":
        text = f"答え: {_s(b.get('text'), 300)}" + ("（既定の動き）" if b.get("default") else "")
    elif kind == "decision":
        text = f"決めました: {_s(b.get('what'), 160)}" + (f"（理由: {_s(b.get('why'), 100)}）" if b.get("why") else "")
    elif kind == "contract":
        text = f"取り決めを更新しました: {_s(b.get('id'), 60)} {_s(b.get('ver'), 20)}"
    elif kind == "outcome":
        text, tone = _outcome(b, who)
        fold = fold or str(b.get("event") or "") in FOLD_EVENTS
    elif kind == "stumble":
        if b.get("event") == "resolved":
            fx = b.get("fix") or {}
            how = " ".join(x for x in (f"PR {fx['pr']}" if fx.get("pr") else "", _s(fx.get("commit"), 8), _s(fx.get("how"), 80)) if x)
            text, tone = f"つまずきが直りました{('（' + how + '）') if how else ''}", "good"
        else:
            text, tone = f"つまずき: {_s(b.get('symptom') or b.get('fingerprint'), 160)}", "bad"
    elif kind == "skill_use":
        text = f"スキルを使いました: {_s(b.get('skill'), 60)} {_s(b.get('version'), 20)}"
    elif kind == "env":
        text = "環境を記録しました"
    elif kind == "cost":
        text = "費用を記録しました"
    elif kind == "machine":
        if b.get("event") == "roles_changed":
            add, rem = "・".join(b.get("added") or []), "・".join(b.get("removed") or [])
            text, tone, fold = f"{_s(b.get('by'), 30)} が {_s(b.get('machine'), 40)} の権限を変えました" + (f"（付けた: {add}）" if add else "") + (f"（外した: {rem}）" if rem else ""), "neutral", False
        else:
            text = "機械の記録"
    else:
        text = KIND_FALLBACK.get(kind, kind)
    return {"id": p["id"], "kind": kind, "at": p.get("at", ""), "who": who, "who_kind": who_kind, "role": role, "text": text or kind, "tone": tone, "fold": fold}


KIND_FALLBACK: dict[str, str] = {}


def status_of(posts: list[dict], task_state: str, last_at_epoch: float, now: float) -> str:
    """スレッドの状態: active（進行中）・gate（関門で待ち）・merged（マージ済み）・failed（失敗）・done（終わった）。"""
    events = [(p["kind"], p.get("body") or {}) for p in posts]
    if any(k == "outcome" and b.get("event") == "merged" for k, b in events):
        return "merged"
    if task_state in ("failed", "quarantined", "rejected") or any(k == "outcome" and b.get("event") == "gave_up" for k, b in events) and task_state not in ("working", "claimed"):
        return "failed"
    last_gate = None
    for k, b in events:
        if k == "outcome" and b.get("event") == "gate_attempt":
            last_gate = _gate_text(b)[1] == "good"
        elif k == "stumble" and b.get("event") != "resolved" and b.get("source") in ("gate",):
            last_gate = False
        elif k == "stumble" and b.get("event") == "resolved":
            last_gate = True
    if task_state in ("completed", "canceled"):
        return "done"
    if last_gate is False:
        return "gate" if now - last_at_epoch < 3 * 86400 else "done"
    if now - last_at_epoch > 3 * 86400 and task_state not in ("claimed", "working", "input_required", "blocked", "review", "submitted"):
        return "done"
    return "active"


STATUS_LABEL = {"active": "進行中", "gate": "関門で待ち", "merged": "マージ済み", "failed": "失敗", "done": "終わった"}
