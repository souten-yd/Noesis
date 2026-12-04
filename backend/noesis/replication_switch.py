"""役割の切り替え（段 R3。設計は docs/REPLICATION.md 6 章）: 予定した切り替え・自動の昇格・戻ったときの突き合わせ・好みの正本への自動の戻り。

どの手順も「**道を持っている側（写し・勝った側）が動かし、相手は受け身**」。相手へ届く道（URL と scope=peer の鍵）は、hello・切り替え・突き合わせの要求に載せて渡し合う（`peer.set_back_channel`）ので、
最初につなぐ 1 回のあとは、どちらの機械からでも・役割が入れ替わっても同じ道を使える。利用者に確認を求めない。止まったら必ず「前の状態」か「次の状態」へ戻り、データは失わない。

- **書き込みの止め方（fence）**: `replication.json` の `fence`。止めるのは API の書き込み（`WriteFence`。写しの操作を当てる /replication/* と、正本の中の呼び出しは通す）と、取得・分析・保守（`replication.is_passive`）。
  予定した切り替えの止めは期限（既定 2 分）で自然に切れる＝途中で止まれば元の正本が再開する。突き合わせで負けた側の止めは、勝った側が戻す（demote）まで解けない（書き込みを続けて 3 台目の食い違いを作らない）。
- **予定した切り替え**（写しが動かす: `switch_to_me`）: begin（正本が止まる）→ 送り箱を空に → 最後の seq まで追いつく → prepare（正本が「同じ seq」と確かめる）→ 写しが正本になる（世代 +1）→ finish（旧い正本が写しになる）。
  正本が写しへ渡せない行（許されない区分）を持っていれば、始めずに断る（切り替えで行を失わない）。
- **自動の昇格**（`promote`）: 写しが正本へ届かない時間が設定（既定 10 分・最短 3 分）を超えたら、自分を正本へ。昇格の前に最初の取り直しが済んでいること（手元が写しとして揃っていること）が条件。
  `repl_log` は「最後に取り込んだ seq」の続きから番号を振る（写しの手元だけの書き込みは記録し直して、次の写しへ配られる）。正本へ送る待ちは手元の仮の反映をそのまま採用する。
- **突き合わせ**（`_merge_drive`）: 互いに届いて両方が正本なら、世代の高い方が勝つ。勝った側は yield（負けた側が書き込みを止める）→ 負けた側の分かれたあとの変更を自然な鍵で足す（replication_merge）→ demote（負けた側は前の DB を diverged-* に残して全部の取り直しで写しになる）。
- **好みの正本**: `preferred`（機械の指紋。空なら platform=qnap の機械）。好みの正本が写しで、遅れ 0・送り箱 0 が 5 分続き、相手が夜の重い仕事の最中でなければ、予定した切り替えで自動で戻す。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import shutil
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from noesis import __version__, auth, config, link, outbox, peer, replica, replication, replication_merge, timeutil
from noesis.replication import ReplicationError, load, save

logger = logging.getLogger("noesis.replication.switch")

TICK = float(os.environ.get("NOESIS_REPL_TICK", "15"))
SWITCH_SECONDS = float(os.environ.get("NOESIS_REPL_SWITCH_SECONDS", "120"))      # 予定した切り替えの時間切れ（過ぎれば元の正本が再開）
RETURN_SECONDS = float(os.environ.get("NOESIS_REPL_RETURN_SECONDS", "300"))      # 好みの正本へ戻す前に、追いつきが続く時間
PROMOTE_DEFAULT, PROMOTE_MIN = 600.0, 180.0
DIVERGED_DAYS = 30
UNREACHABLE_NOTICE = float(os.environ.get("NOESIS_REPL_UNREACHABLE_NOTICE", "300"))      # 正本に届かない時間がこれを超えたら要対応（既定 5 分）
NOTICE_DAYS = 7

_boot = time.monotonic()
_rt: dict = {"primary_ok": _boot, "winner_ok": _boot, "peer": None, "peer_error": "", "caught_since": None, "hello_for": "", "switch": {"phase": "", "error": "", "at": ""},
             "next_auto": 0.0, "merge_error": "", "was_replica": False}
_switch_lock = threading.Lock()
_merge_lock = threading.Lock()


def promote_after() -> float:
    env = os.environ.get("NOESIS_REPL_PROMOTE_SECONDS")      # 試験が短くする（本番は設定の promote_seconds・最短 3 分）
    if env:
        return float(env)
    return max(PROMOTE_MIN, float(load().get("promote_seconds") or PROMOTE_DEFAULT))


def note_reachable() -> None:
    """「正本に届かない時間」の起こりを今にする（つないだ直後・写しになった直後・取り直しの最中・同期の成功）。
    起こりが Noesis の起動時刻のままだと、長く動いていた空の機械が写しになった瞬間に「何時間も届いていない」ことになり、最初の取り直しの最中に通信が一度遅れただけで昇格してしまう。"""
    _rt["primary_ok"] = time.monotonic()


def _last_ok() -> float:
    return max(_rt["primary_ok"], float(replica.runtime().get("ok_mono") or 0.0))      # 同期が通っていれば届いている


def busy() -> bool:
    """切り替え・突き合わせの最中か（自動更新が待つ）。"""
    return _switch_lock.locked() or _merge_lock.locked()


# ---- 自分の状態 ----

def my_fingerprint() -> str:
    return link.hub_identity()["fingerprint"]


def info() -> dict:
    """役割に関わらず返す、この機械の状態（GET /replication/info。相手が生存・役割・世代・遅れを見る）。"""
    cfg = load()
    con = replication.ro()
    try:
        latest = replication.latest_seq(con)
        applied = replication.meta(con, "applied_seq", "")
    finally:
        con.close()
    f = replication.fence_state(cfg)
    return {"role": cfg["role"], "epoch": int(cfg["epoch"]), "cluster_id": cfg["cluster_id"], "version": __version__, "platform": config.platform(), "fingerprint": my_fingerprint(), "name": _label(),
            "preferred": cfg["preferred"], "preferred_at": cfg["preferred_at"], "fence": {"kind": f["kind"], "until": f.get("until")} if f else None, "latest": latest,
            "applied_seq": int(applied) if applied != "" else None, "outbox_pending": outbox.counts()["pending"], "promoted_at": cfg["promoted_at"],
            "last_seen_primary_seq": int(cfg["last_seen_primary_seq"] or 0), "at": timeutil.now_iso()}


def i_am_preferred(cfg: dict, peer_info: dict | None) -> bool:
    if cfg["preferred"]:
        return cfg["preferred"] == my_fingerprint()
    return config.platform() == "qnap" and (peer_info or {}).get("platform") != "qnap"


def set_preferred(choice: str) -> dict:
    """「この機械を普段の正本にする」(self)・「相手を普段の正本にする」(peer)・「機械の種類で決める（QNAP）」(auto)。相手へは次の確認のとき自動で伝わる（新しい方を採る）。"""
    if choice == "self":
        fp = my_fingerprint()
    elif choice == "peer":
        fp = str((_rt["peer"] or {}).get("fingerprint") or peer._state().get("peer_fingerprint") or "")  # noqa: SLF001
        if not fp:
            raise ReplicationError("相手の機械がまだ分かりません（つないで同期したあとに選べます）", 409)
    elif choice == "auto":
        fp = ""
    else:
        raise ReplicationError("self・peer・auto のどれかです", 422)
    return save({"preferred": fp, "preferred_at": timeutil.now_iso()})


def set_promote_minutes(minutes: int) -> dict:
    return save({"promote_seconds": max(int(PROMOTE_MIN), int(minutes) * 60)})


def _notice(text: str) -> None:
    save({"notice": {"at": timeutil.now_iso(), "text": text}})
    logger.warning("%s", text)


def attention() -> list[str]:
    """診断の要対応に出す行（知らせは NOTICE_DAYS 日、利用者が消すまで）。"""
    cfg = load()
    out: list[str] = []
    n = cfg.get("notice")
    if isinstance(n, dict) and n.get("text"):
        try:
            age = datetime.now(timezone.utc) - datetime.strptime(n["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            age = timedelta(0)
        if age < timedelta(days=NOTICE_DAYS):
            out.append(n["text"])
    f = replication.fence_state(cfg)
    if f and f.get("kind") == "yield":
        out.append("世代の高い相手の正本へ合わせている最中のため、この Noesis は書き込みを止めています（相手が戻ると自動で合わせます）")
    n_un = unreachable_seconds(cfg)
    if n_un >= UNREACHABLE_NOTICE:      # 正本に長く届かない（昇格までの時間の前に知らせる。届けば自動で消える）
        left = max(0, int(promote_after()) - n_un)
        out.append(f"正本の Noesis に {n_un // 60} 分届いていません。" + (f"あと約 {max(1, left // 60)} 分続くと、この Noesis が自動で正本になります" if left else "まもなくこの Noesis が自動で正本になります"))
    if _rt["merge_error"]:
        out.append(f"分かれていたデータの突き合わせが止まっています: {_rt['merge_error'][:100]}（自動で再試行します）")
    sw = _rt["switch"]
    if sw.get("error") and not busy():      # 切り替えが断られたまま（例: 機密の行を写しへ渡せない設定）。switch.error にだけ残ると気づけなかった（R5 の予行演習・2026-12-02）
        out.append(f"正本の切り替えができていません: {str(sw['error'])[:110]}")
    return out


def dismiss_notice() -> None:
    save({"notice": None})


def _me(cfg: dict) -> dict:
    """この機械の同期の数字（エキスパートの欄。世代・cluster_id・seq・floor・送り箱）。"""
    con = replication.ro()
    try:
        latest, floor, applied = replication.latest_seq(con), int(replication.meta(con, "floor", "1")), replication.meta(con, "applied_seq", "")
        items = int(con.execute("SELECT COUNT(*) FROM news_items").fetchone()[0])      # 画面が「この機械は空か」で案内を変える
    finally:
        con.close()
    return {"items": items, "platform": config.platform(), "name": _label(), "fingerprint": my_fingerprint(), "version": __version__, "cluster_id": cfg["cluster_id"], "latest": latest, "floor": floor,
            "applied_seq": int(applied) if applied != "" else None, "outbox": outbox.counts()}


def diverged_list() -> list[dict]:
    """負けた側の前の DB（diverged-*）の置き場と期限（30 日。prune_diverged が消す）。"""
    out = []
    for p in sorted(replica.rep_dir().glob("diverged-*")):
        try:
            at = p.stat().st_mtime
        except OSError:
            continue
        out.append({"name": p.name, "at": datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "expires": datetime.fromtimestamp(at + DIVERGED_DAYS * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "path": f"replication/{p.name}"})
    return out


def unreachable_seconds(cfg: dict | None = None) -> int:
    """写しが正本に届いていない時間（秒）。正本・まだ一度も確かめていないときは 0。"""
    cfg = cfg or load()
    if cfg["role"] != "replica" or _rt["peer"] is not None and _rt["peer"].get("role") == "primary":
        return 0
    return max(0, int(time.monotonic() - _last_ok()))


def state() -> dict:
    """画面（R4）と診断が読む、切り替えの状態。"""
    cfg = load()
    f = replication.fence_state(cfg)
    return {"role": cfg["role"], "epoch": cfg["epoch"], "preferred": cfg["preferred"], "preferred_at": cfg["preferred_at"], "promote_seconds": int(promote_after()),
            "fence": {"kind": f["kind"], "until": f.get("until")} if f else None, "promoted_at": cfg["promoted_at"], "last_seen_primary_seq": cfg["last_seen_primary_seq"],
            "switch": dict(_rt["switch"]), "switching": busy(), "peer": _rt["peer"], "peer_error": _rt["peer_error"], "unreachable_seconds": unreachable_seconds(cfg),
            "last": cfg["last"], "notice": cfg["notice"], "merge": cfg["merge"], "me": _me(cfg), "diverged": diverged_list(),
            "i_am_preferred": i_am_preferred(cfg, _rt["peer"]), "attention": attention()}


def banner() -> dict:
    """全部の利用者の画面の上の細い帯が読む、最小の状態（機密なし。写し・切り替え中・書き込み停止中だけ帯が出る）。"""
    cfg = load()
    f = replication.fence_state(cfg)
    other = _rt["peer"] or {}
    st = peer._state()  # noqa: SLF001
    return {"role": cfg["role"], "fence": f["kind"] if f else None, "switching": busy(), "phase": _rt["switch"].get("phase", ""), "my_platform": config.platform(), "my_name": _label(),
            "peer_platform": other.get("platform") or st.get("peer_platform", ""), "peer_name": other.get("name") or st.get("name", ""), "pending": outbox.counts()["pending"] if cfg["role"] == "replica" else 0}


# ---- 相手の版 ----

def note_peer_version(version: str) -> None:
    """相手が付けてきた版（X-Noesis-Version）を覚える。版が変わったときと 1 時間に 1 回だけ書く（書き込みを増やさない）。"""
    if not version or len(version) > 40:
        return
    seen = load().get("peer_seen") or {}
    if seen.get("version") == version and time.time() - float(seen.get("at") or 0) < 3600:
        return
    save({"peer_seen": {"version": version, "at": time.time()}})


def peer_seen() -> tuple[str | None, float | None]:
    """(相手の版, 最後に届いてからの時間)。まだ届いていなければ (None, None)。"""
    seen = load().get("peer_seen")
    if not isinstance(seen, dict) or not seen.get("version"):
        return None, None
    return str(seen["version"]), max(0.0, (time.time() - float(seen.get("at") or 0)) / 3600)


# ---- 書き込みを止める層 ----

class WriteFence:
    """fence が立っているあいだ、API の書き込みを 503 で断る（読むだけ）。通すもの: /replication/*（切り替え・送り箱・突き合わせ）・ログイン・正本の中の呼び出し（写しの操作を当てる）。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS") or not scope["path"].startswith("/api/v1/") or not replication.fenced():
            return await self.app(scope, receive, send)
        rel = scope["path"][7:]
        if rel.startswith("/replication/") or rel in ("/auth/login", "/auth/logout") or (rel.startswith("/board/tasks/") and rel.endswith("/extend")):      # 掲示板の期限の延長は通す（取得済みの仕事は切り替え中も続く。新しい取得・書き込みは断る）
            return await self.app(scope, receive, send)
        given = dict(scope["headers"]).get(auth.INTERNAL_HEADER.encode(), b"").decode()
        if given and hmac.compare_digest(given, auth.internal_secret()):
            return await self.app(scope, receive, send)
        body = json.dumps({"detail": "正本の切り替え中のため、いまは書き込めません（読むだけです。数分で自動で戻ります）"}, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": 503, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"retry-after", b"30")]})
        await send({"type": "http.response.body", "body": body})


# ---- 相手へ届く道を渡し合う ----

def _label() -> str:
    """この機械の名前（hostname。画面で「QNAP『名前』」と見分けるのに使う）。"""
    return " ".join((socket.gethostname() or "noesis").split())[:60]


def _hello_body(cl_peer_name: str = "") -> dict:
    cfg = load()
    st = peer._state()  # noqa: SLF001
    label = _label()
    return {"cluster_id": cfg["cluster_id"], "port": config.listen()[1], "name": label, "token": peer.mint_back_token(label), "sens": st.get("sensitivities") or ["public"],
            "fingerprint": my_fingerprint(), "version": __version__, "platform": config.platform()}


def remember_peer(host: str, body: dict) -> None:
    """相手が送ってきた道（URL は、届いた接続の相手のアドレス＋相手の port）を覚える。同じなら何も書かない。"""
    token, port = str(body.get("token") or ""), body.get("port")
    if not token.startswith(auth.TOKEN_PREFIX) or not isinstance(port, int) or not 0 < port < 65536:
        raise ReplicationError("相手の道の形が正しくありません", 422)
    if host.startswith("::ffff:"):
        host = host[7:]
    url = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    cur = peer.back_credentials()
    if cur == (url, token):
        return
    sens = [s for s in (body.get("sens") or []) if s in ("public", "confidential", "vault")]
    peer.set_back_channel(url, str(body.get("name") or "")[:60], token, sens=sens, fingerprint=str(body.get("fingerprint") or ""))


def hello(host: str, body: dict) -> dict:
    cfg = load()
    if cfg["role"] not in ("primary", "replica") or body.get("cluster_id") != cfg["cluster_id"]:
        raise ReplicationError("別の組の Noesis です", 409)
    remember_peer(host, body)
    return {"ok": True, **info()}


def _say_hello(cl) -> None:
    cl.post("/api/v1/replication/hello", _hello_body())


# ---- 正本の側（受け身） ----

def _need_primary(cluster_id: str) -> dict:
    cfg = load()
    if cfg["role"] != "primary" or not cfg["cluster_id"]:
        raise ReplicationError("この Noesis はいま正本ではありません", 409)
    if cluster_id != cfg["cluster_id"]:
        raise ReplicationError("別の組の Noesis です", 409)
    return cfg


def _heavy_work() -> str:
    from noesis import analysis, service

    if analysis._running[0]:  # noqa: SLF001
        return "夜の分析・取り出しの最中です"
    if service._running.locked():  # noqa: SLF001
        return "記事の取得の最中です"
    return ""


def _log_latest() -> int:
    con = replication.ro()
    try:
        return replication.latest_seq(con)
    finally:
        con.close()


def _my_fence(kind: str, fid: str = "") -> dict:
    f = replication.fence_state()
    if not f or f.get("kind") != kind or (fid and f.get("id") != fid):
        raise ReplicationError("切り替えの手順は終わったか、時間切れで元に戻りました", 409)
    return f


def sw_begin(allowed: frozenset[str], host: str, body: dict) -> dict:
    cfg = _need_primary(str(body.get("cluster_id", "")))
    if replication.fenced():
        raise ReplicationError("別の切り替えの最中です", 409)
    if int(body.get("epoch", -1)) != int(cfg["epoch"]):
        raise ReplicationError("世代が合いません（先に同期が済むのを待ってください）", 409)
    n = replication.forbidden_total(allowed)
    if n:
        raise ReplicationError(f"写しへ渡せない行が {n} 件あります（機密の区分）。このまま役割を渡すと失われるため、切り替えません", 409)
    if body.get("auto") and (why := _heavy_work()):
        raise ReplicationError(f"{why}。終わってから戻します", 409)
    remember_peer(host, body)
    fid = uuid.uuid4().hex
    save({"fence": {"kind": "switch", "id": fid, "until": time.time() + SWITCH_SECONDS, "phase": "begin", "to_epoch": int(cfg["epoch"]) + 1}})
    return {"id": fid, "seconds": SWITCH_SECONDS, "epoch": int(cfg["epoch"]), "latest": _log_latest()}


def sw_status(fid: str) -> dict:
    f = _my_fence("switch", fid)
    replication.refresh_configs(force=True)
    return {"latest": _log_latest(), "left": max(0.0, float(f["until"]) - time.time())}


def sw_prepare(fid: str, applied: int) -> dict:
    f = _my_fence("switch", fid)
    replication.refresh_configs(force=True)
    latest = _log_latest()
    if latest != int(applied):
        raise ReplicationError(f"まだ追いついていません（{applied}/{latest}）", 409)
    save({"fence": {**f, "phase": "prepared", "applied": latest, "until": time.time() + SWITCH_SECONDS}})
    return {"ok": True, "epoch": int(load()["epoch"]), "to_epoch": int(f["to_epoch"])}


def mark_diverged() -> None:
    """次の全部の取り直しで、前の DB を diverged-<時刻> として 30 日残す印（replica._swap が読む）。"""
    p = replica.rep_dir() / "diverged.json"
    p.write_text(json.dumps({"at": timeutil.now_iso()}), encoding="utf-8")


def sw_finish(fid: str, to_epoch: int) -> dict:
    """旧い正本が写しになる。DB が相手と同じ seq（straggler なし）ならそのまま続きから、書き込みが紛れていれば全部の取り直し（前の DB は diverged-* に残す）。"""
    f = _my_fence("switch", fid)
    if f.get("phase") != "prepared" or int(to_epoch) != int(f["to_epoch"]):
        raise ReplicationError("切り替えの手順が合いません", 409)
    cfg = load()
    latest = _log_latest()
    clean = latest == int(f.get("applied", -1))
    if clean:
        replication.rebase_log(latest, keep_local=False)
        replication.set_marks(latest, cfg["cluster_id"], int(to_epoch))
    else:
        mark_diverged()
        replication.set_marks(None, "", 0)
    save({"role": "replica", "epoch": int(to_epoch), "applied_seq": latest if clean else 0, "fence": None, "promoted_at": "", "last_seen_primary_seq": 0, "merge": None,
          "last": {"at": timeutil.now_iso(), "kind": "switch", "result": "写しになりました（予定した切り替え）", "clean": clean}})
    _notice(f"予定した切り替えで、相手の Noesis が正本になりました（世代 {to_epoch}）。この Noesis は写しです")
    replica.wake()
    return {"ok": True, "clean": clean}


def sw_abort(fid: str) -> dict:
    f = replication.fence_state()
    if f and f.get("kind") == "switch" and f.get("id") == fid:
        save({"fence": None})
    return {"ok": True}


# ---- 突き合わせの受け身（負けた側） ----

def _i_win_tie(peer_info: dict, cfg: dict) -> bool:
    """同じ世代で両方が正本のときの決め方（ありえないはずだが、決まらないよりよい）: 好みの正本、無ければ指紋の大きい方。"""
    pref = cfg["preferred"] or peer_info.get("preferred") or ""
    if pref:
        return pref == my_fingerprint()
    return my_fingerprint() > str(peer_info.get("fingerprint") or "")


def do_yield(host: str, body: dict) -> dict:
    cfg = _need_primary(str(body.get("cluster_id", "")))
    won = int(body.get("epoch", 0))
    if won < int(cfg["epoch"]) or (won == int(cfg["epoch"]) and _i_win_tie({"fingerprint": body.get("fingerprint"), "preferred": ""}, cfg)):
        raise ReplicationError("世代が自分より低い相手には合わせません", 409)
    remember_peer(host, body)
    f = replication.fence_state(cfg)
    if not f or f.get("kind") != "yield":
        if replication.save_if(lambda c: c["role"] == "primary", {"fence": {"kind": "yield", "common_seq": int(body.get("common_seq", 0)), "winner_epoch": won, "since": time.time()}}) is None:
            raise ReplicationError("この Noesis はいま正本ではありません", 409)
        logger.warning("世代の高い相手（世代 %s）が正本のため、書き込みを止めました（分かれたあとの変更は相手へ足されます）", won)
    return {"ok": True, "latest": _log_latest(), "epoch": int(cfg["epoch"])}


def diverged_page(allowed: frozenset[str], since: int, limit: int) -> dict:
    f = replication.fence_state()
    if not f or f.get("kind") != "yield":
        raise ReplicationError("書き込みを止めていないため、分かれた分は渡せません", 409)
    return replication_merge.build(since, max(1, min(limit, replication_merge.PAGE_ROWS)), allowed)


def do_demote(body: dict) -> dict:
    cfg = _need_primary(str(body.get("cluster_id", "")))
    f = _my_fence("yield")
    if int(body.get("epoch", 0)) != int(f["winner_epoch"]):
        raise ReplicationError("世代が合いません", 409)
    replication.refresh_configs(force=True)
    latest = _log_latest()
    if latest != int(body.get("merged_until", -1)):
        raise ReplicationError(f"足し終えたあとに書き込みがありました（{body.get('merged_until')}/{latest}）。続きを足します", 409)
    mark_diverged()
    replication.set_marks(None, "", 0)      # 先に印を消す（役割を替えたあと古い続きを当てない）
    report = body.get("report") or {}
    save({"role": "replica", "epoch": int(f["winner_epoch"]), "applied_seq": 0, "fence": None, "promoted_at": "", "last_seen_primary_seq": 0, "merge": None,
          "last": {"at": timeutil.now_iso(), "kind": "merge", "result": "負けた側として写しになりました", "report": report}})
    _notice(replication_merge.summary(report) if report else "世代の高い相手の正本へ合わせました。前のデータは replication/diverged-* に残しています")
    replica.wake()
    return {"ok": True, "epoch": int(cfg["epoch"])}


def prefer(body: dict) -> dict:
    cfg = load()
    at = str(body.get("preferred_at") or "")
    if at > str(cfg["preferred_at"] or ""):
        save({"preferred": str(body.get("preferred") or ""), "preferred_at": at})
    return {"ok": True}


# ---- 昇格（写し → 正本） ----

def promote(reason: str, *, peer_epoch: int = 0, notice: str = "", recheck: bool = False) -> dict:
    """写しが自分を正本にする（世代 +1）。手元が写しとして揃っていなければ断る（古い・空の DB を正本にしない）。"""
    if not replica._lock.acquire(timeout=60):  # noqa: SLF001
        raise ReplicationError("同期の最中です", 409)
    try:
        cfg = load()
        if cfg["role"] != "replica":
            raise ReplicationError("写しではありません", 409)
        if (replica.rep_dir() / "swap.json").exists():
            raise ReplicationError("取り直しの差し替えの最中です", 409)
        if recheck and time.monotonic() - _last_ok() < promote_after():
            raise ReplicationError("取り直しの最中に正本へ届いたため、昇格しません", 409)      # 取り直しの終わりを待つ間に状況が変わった
        applied = replica.applied_seq()
        if applied is None or not cfg["cluster_id"]:
            raise ReplicationError("まだ正本の写しが揃っていないため、正本にはなれません", 409)
        epoch = max(int(cfg["epoch"]), int(peer_epoch)) + 1
        relogged = replication.rebase_log(applied, keep_local=True)
        replication.set_marks(None, "", 0)
        dropped = outbox.counts()["pending"]
        _drop_pending_ops()
        save({"role": "primary", "epoch": epoch, "promoted_at": timeutil.now_iso(), "last_seen_primary_seq": applied, "fence": None, "applied_seq": applied, "merge": None,
              "last": {"at": timeutil.now_iso(), "kind": "promote", "reason": reason, "epoch": epoch, "seq": applied, "relogged": relogged, "pending_ops_adopted": dropped}})
        logger.warning("正本になりました（%s・世代 %s・seq %s）", reason, epoch, applied)
        replica._rt["attention"] = ""  # noqa: SLF001
    finally:
        replica._lock.release()  # noqa: SLF001
    if notice:
        extra = f"（正本へ送る待ちだった操作 {dropped} 件は、手元の反映をそのまま採用しました）" if dropped else ""
        _notice(notice.format(epoch=epoch) + extra)
    threading.Thread(target=_after_promote, daemon=True, name="noesis-after-promote").start()
    return {"epoch": epoch, "seq": applied}


def _drop_pending_ops() -> None:
    """正本へ送る待ち（pending）は、昇格した機械の手元の反映をそのまま採る（送り先が無くなる）。送れなかった操作（failed）は残す。"""
    def do(c):
        c.execute("DELETE FROM ops WHERE state IN ('pending', 'staged')")
    if outbox._path().exists():  # noqa: SLF001
        outbox._run(do)  # noqa: SLF001


def _after_promote() -> None:
    try:
        from noesis import analytics

        analytics.bump()
        analytics.ensure()
    except Exception:  # noqa: BLE001 - 取得・分析は次の周期で始まる。集計の表は読むとき作り直す
        logger.exception("昇格のあとの集計の用意に失敗しました")


def promote_from_yield() -> None:
    """突き合わせで負けて止まっている側が、勝った側へ長く届かないとき、自分を正本へ戻す（世代は相手より上へ）。相手が戻れば、こんどは相手が負けて足される。"""
    cfg = load()
    f = _my_fence("yield")
    epoch = max(int(cfg["epoch"]), int(f["winner_epoch"])) + 1
    save({"role": "primary", "epoch": epoch, "promoted_at": timeutil.now_iso(), "last_seen_primary_seq": int(f.get("common_seq", 0)), "fence": None, "merge": None,
          "last": {"at": timeutil.now_iso(), "kind": "promote", "reason": "yield-timeout", "epoch": epoch}})
    _notice(f"相手の Noesis に届かないため、この Noesis が正本に戻りました（世代 {epoch}）。相手が戻ると、分かれた分を自動で合わせます")


# ---- 予定した切り替え（写しが動かす） ----

def switch_to_me(auto: bool = False) -> dict:
    """写しが正本になる（予定した切り替え）。どこで止まっても、正本は期限で再開し、データは失われない。"""
    if not _switch_lock.acquire(blocking=False):
        raise ReplicationError("切り替えの最中です", 409)
    sw = _rt["switch"]
    sw.update(phase="始めています", error="", at=timeutil.now_iso())
    cl = None
    fid = ""
    try:
        cfg = load()
        if cfg["role"] != "replica" or replica.applied_seq() is None:
            raise ReplicationError("写しとして揃っていないため、切り替えられません", 409)
        cl = peer.make_client()
        body = {**_hello_body(), "epoch": int(cfg["epoch"]), "auto": auto}
        begin = cl.post("/api/v1/replication/switch/begin", body)
        fid = begin["id"]
        until = time.monotonic() + float(begin["seconds"]) - 10
        sw["phase"] = "正本が書き込みを止めました。送り箱を空にしています"
        while outbox.counts()["pending"]:
            if time.monotonic() > until:
                raise ReplicationError("送り箱を空にできませんでした（時間切れ）", 504)
            res = outbox.flush(cl)
            if res.get("busy") or not res.get("ok", True):
                time.sleep(0.5)
        sw["phase"] = "最後の変更まで追いついています"
        prepared = None
        while True:
            if time.monotonic() > until:
                raise ReplicationError("追いつけませんでした（時間切れ）", 504)
            st = cl.get("/api/v1/replication/switch/status", id=fid)
            res = replica.sync(cl, time.monotonic() + 20, force_files=True)
            applied = replica.applied_seq() or 0
            if res.get("busy"):
                time.sleep(0.3)
                continue
            if not res.get("ok", True):
                raise ReplicationError(f"追いつけませんでした: {res.get('error', '')}", 502)
            if applied >= int(st["latest"]) and not res.get("more") and not outbox.counts()["pending"]:
                try:
                    prepared = cl.post("/api/v1/replication/switch/prepare", {"id": fid, "applied_seq": applied})
                    break
                except peer.PeerError as exc:
                    if exc.status != 409:
                        raise
                    time.sleep(0.3)      # 正本の最新が進んだ（設定の文書など）。もう一度追いつく
        sw["phase"] = "正本になります"
        try:
            replication.applied_ops_import(cl.get("/api/v1/replication/applied_ops").get("ops", []))      # 同じ操作を 2 回当てない
        except Exception:  # noqa: BLE001 - 引き継ぎに失敗したら切り替えない（二重に当たる恐れ）
            raise ReplicationError("正本が受けた操作の覚えを引き継げませんでした", 502) from None
        got = promote("switch", peer_epoch=int(prepared["epoch"]), notice="")
        sw["phase"] = "相手を写しにしています"
        for attempt in range(4):
            try:
                cl.post("/api/v1/replication/switch/finish", {"id": fid, "to_epoch": got["epoch"]})
                break
            except Exception as exc:  # noqa: BLE001 - 届かなければ、相手の止めが切れたあと突き合わせが合わせる（失われない）
                logger.warning("切り替えの最後の連絡が届きませんでした（%s）: %s", attempt + 1, exc)
                time.sleep(1.0)
        _notice(f"予定した切り替えで、この Noesis が正本になりました（世代 {got['epoch']}）" + ("（好みの正本へ自動で戻しました）" if auto else ""))
        sw.update(phase="", error="")
        return {"ok": True, "epoch": got["epoch"]}
    except Exception as exc:
        msg = getattr(exc, "message", None) or f"{type(exc).__name__}"
        sw.update(phase="", error=msg)
        logger.warning("予定した切り替えをやめました（元の正本が再開します）: %s", msg)
        if cl is not None and fid:
            try:
                cl.post("/api/v1/replication/switch/abort", {"id": fid})
            except Exception:  # noqa: BLE001 - 届かなくても、期限で元の正本が再開する
                pass
        raise
    finally:
        if cl is not None:
            cl.close()
        _switch_lock.release()


def request_switch() -> dict:
    """画面の「いま切り替える」。写しならいま動かし（別のスレッド）、正本なら相手の写しへ動かすよう頼む。"""
    cfg = load()
    if cfg["role"] == "replica":
        if _switch_lock.locked():
            raise ReplicationError("切り替えの最中です", 409)
        threading.Thread(target=_bg_switch, daemon=True, name="noesis-switch").start()
        return {"started": True, "by": "self"}
    if cfg["role"] == "primary":
        try:
            cl = peer.make_client()
        except peer.PeerError as exc:      # 相手の道（hello で届く）をまだ受け取っていない。500 にせず、待てば通ると伝える
            raise ReplicationError(f"相手の道をまだ受け取っていません。少し待ってからもう一度: {exc.message}", 409) from None
        try:
            cl.post("/api/v1/replication/switch/request", {"cluster_id": cfg["cluster_id"]})
        except peer.PeerError as exc:
            raise ReplicationError(f"相手の写しへ頼めませんでした: {exc.message}", 502) from None
        finally:
            cl.close()
        return {"started": True, "by": "peer"}
    raise ReplicationError("同期していません", 409)


def _bg_switch(auto: bool = False) -> None:
    try:
        switch_to_me(auto)
    except Exception:  # noqa: BLE001 - 理由は _rt["switch"]["error"] とログに残る
        pass


def request_from_primary(host: str, body: dict) -> dict:
    """正本から「あなたが正本になって」と頼まれた（写し側）。"""
    cfg = load()
    if cfg["role"] != "replica" or body.get("cluster_id") != cfg["cluster_id"]:
        raise ReplicationError("写しではないか、別の組です", 409)
    if _switch_lock.locked():
        raise ReplicationError("切り替えの最中です", 409)
    threading.Thread(target=_bg_switch, daemon=True, name="noesis-switch").start()
    return {"started": True}


# ---- 突き合わせ（勝った側が動かす） ----

def _decide(cfg: dict, other: dict) -> str:
    """両方が正本のとき: "me"（勝ち）か "other"。"""
    mine, theirs = int(cfg["epoch"]), int(other.get("epoch") or 0)
    if mine != theirs:
        return "me" if mine > theirs else "other"
    return "me" if _i_win_tie(other, cfg) else "other"


def _merge_drive(cl, other: dict) -> None:
    if not _merge_lock.acquire(blocking=False):
        return
    try:
        cfg = load()
        if replication.fenced():
            return
        t0 = time.monotonic()
        common = int(cfg["last_seen_primary_seq"] or 0)
        body = {**_hello_body(), "epoch": int(cfg["epoch"]), "common_seq": common}
        cl.post("/api/v1/replication/yield", body)
        prior = cfg.get("merge") or {}
        resume = prior.get("peer_epoch") == other.get("epoch") and prior.get("peer_cluster") == other.get("cluster_id")
        cursor = int(prior["cursor"]) if resume else common
        tot: dict = dict(prior.get("totals") or {}) if resume else {}
        replication.applied_ops_import(cl.get("/api/v1/replication/applied_ops").get("ops", []))
        while True:
            page = cl.get("/api/v1/replication/diverged", since=cursor, limit=replication_merge.PAGE_ROWS)
            st = replication_merge.apply(page, split_at=cfg["promoted_at"])
            replication_merge.totals(tot, st)
            tot.setdefault("not_merged", {})
            for k, n in (page.get("skipped") or {}).items():
                tot["not_merged"][k] = tot["not_merged"].get(k, 0) + n
            tot["withheld"] = tot.get("withheld", 0) + int(page.get("withheld") or 0)
            cursor = int(page["until"])
            save({"merge": {"peer_epoch": other.get("epoch"), "peer_cluster": other.get("cluster_id"), "cursor": cursor, "totals": tot}})
            if not page["has_more"]:
                break
        try:
            from noesis import analytics

            analytics.bump()
        except Exception:  # noqa: BLE001
            pass
        tot["seconds"] = round(time.monotonic() - t0, 1)
        cl.post("/api/v1/replication/demote", {"cluster_id": cfg["cluster_id"], "epoch": int(cfg["epoch"]), "merged_until": cursor, "report": tot})
        save({"merge": None, "last": {"at": timeutil.now_iso(), "kind": "merge", "result": "勝った側として合わせました", "report": tot}})
        _notice(replication_merge.summary(tot))
        _rt["merge_error"] = ""
    except peer.PeerError as exc:
        _rt["merge_error"] = exc.message      # 足りなければ（demote の 409 など）次の周期で続きから（冪等）
        logger.warning("突き合わせが途中です（続きから再試行します）: %s", exc.message)
    except Exception as exc:  # noqa: BLE001
        _rt["merge_error"] = f"{type(exc).__name__}"
        logger.exception("突き合わせに失敗しました（続きから再試行します）")
    finally:
        _merge_lock.release()


# ---- 見張り ----

def _probe(timeout: float = 5.0) -> dict | None:
    if peer.back_credentials() is None:
        return None
    cl = peer.make_client(timeout)
    try:
        got = cl.get("/api/v1/replication/info")
        _rt["peer_error"] = ""
        return got
    except Exception as exc:  # noqa: BLE001 - 届かない・相手が古い。数えるだけ（昇格は時間で決まる）
        _rt["peer_error"] = getattr(exc, "message", None) or type(exc).__name__
        return None
    finally:
        cl.close()


def _replica_tick(cfg: dict) -> None:
    if _switch_lock.locked():
        return
    now = time.monotonic()
    if not _rt["was_replica"]:
        _rt["was_replica"] = True      # 写しになった直後（つないだ直後・戻された直後）。ここから数え始める
        _rt["primary_ok"] = now
    if replica._lock.locked():  # noqa: SLF001 - 同期・取り直しの最中は正本と話している途中。届かない扱いにしない（大きな写真の転送で info が遅れても昇格しない）
        _rt["primary_ok"] = now
    other = _probe()
    same = other is not None and other.get("role") == "primary" and (not cfg["cluster_id"] or other.get("cluster_id") == cfg["cluster_id"])
    _rt["peer"] = other
    if same:
        _rt["primary_ok"] = now
        note_peer_version(str(other.get("version") or ""))
        _sync_preferred(cfg, other)
        key = f"{peer.back_credentials()}:{other.get('epoch')}"
        if _rt["hello_for"] != key:
            cl = peer.make_client()
            try:
                _say_hello(cl)
                _rt["hello_for"] = key
            except Exception as exc:  # noqa: BLE001 - 次の周期でもう一度
                logger.info("hello を送れませんでした: %s", exc)
            finally:
                cl.close()
        _auto_return(cfg, other, now)
        return
    _rt["caught_since"] = None
    if now - _last_ok() >= promote_after():
        try:
            promote("auto", recheck=True, peer_epoch=int((other or {}).get("epoch") or 0), notice="相手の Noesis に届かないため、この Noesis が正本になりました（世代 {epoch}）。相手が戻ると、分かれた分を自動で合わせて、元の正本へ戻せます")
        except ReplicationError as exc:
            logger.info("昇格しませんでした: %s", exc.message)
            _rt["primary_ok"] = now - promote_after() + 60      # 条件が整うまで 1 分ごとに確かめ直す


def _sync_preferred(cfg: dict, other: dict) -> None:
    theirs, mine = str(other.get("preferred_at") or ""), str(cfg["preferred_at"] or "")
    if theirs > mine:
        save({"preferred": str(other.get("preferred") or ""), "preferred_at": theirs})
    elif mine > theirs:
        cl = peer.make_client()
        try:
            cl.post("/api/v1/replication/prefer", {"preferred": cfg["preferred"], "preferred_at": mine})
        except Exception as exc:  # noqa: BLE001
            logger.info("好みの正本を相手へ伝えられませんでした: %s", exc)
        finally:
            cl.close()


def _auto_return(cfg: dict, other: dict, now: float) -> None:
    """好みの正本が写しで、遅れ 0・送り箱 0 が RETURN_SECONDS 続いたら、予定した切り替えで戻す。相手が重い仕事の最中なら断られて、次の機会に。"""
    cfg = load()
    if not i_am_preferred(cfg, other) or replication.fenced():
        _rt["caught_since"] = None
        return
    applied = replica.applied_seq()
    caught = applied is not None and applied >= int(other.get("latest") or 0) and not outbox.counts()["pending"] and not replica.runtime()["error"]
    if not caught:
        _rt["caught_since"] = None
        return
    if _rt["caught_since"] is None:
        _rt["caught_since"] = now
    if now - _rt["caught_since"] < RETURN_SECONDS or now < _rt["next_auto"]:
        return
    try:
        switch_to_me(auto=True)
    except Exception as exc:  # noqa: BLE001 - 理由は state() に出る。しばらくしてもう一度
        _rt["next_auto"] = now + max(30.0, min(RETURN_SECONDS, 300.0))
        logger.info("好みの正本へ戻せませんでした: %s", getattr(exc, "message", exc))


def _primary_tick(cfg: dict) -> None:
    f = cfg.get("fence")
    if f and f.get("kind") == "switch" and replication.fence_state(cfg) is None:
        replication.save_if(lambda c: c["role"] == "primary" and (c.get("fence") or {}).get("kind") == "switch" and replication.fence_state(c) is None, {"fence": None})      # 予定した切り替えが時間切れ: 元の正本が再開する
        logger.warning("切り替えが時間切れになったため、正本として再開しました")
        _notice("予定した切り替えが途中で止まったため、この Noesis は正本のまま再開しました")
        f = None
    if _merge_lock.locked():
        return
    if replication.fence_state(cfg) is not None and (replication.fence_state(cfg) or {}).get("kind") == "switch":
        return      # 予定した切り替えの途中（相手が先に正本になっていても、finish が届く・期限が切れるのを待つ。自分から止め直さない）
    other = _probe()
    _rt["peer"] = other
    now = time.monotonic()
    fy = replication.fence_state(cfg)
    if fy and fy.get("kind") == "yield":
        if other is not None and other.get("role") == "primary" and int(other.get("epoch") or 0) >= int(fy["winner_epoch"]):
            _rt["winner_ok"] = now
        elif now - _rt["winner_ok"] >= promote_after():
            promote_from_yield()
        return
    _rt["winner_ok"] = now
    if other is None or other.get("cluster_id") != cfg["cluster_id"]:
        return
    note_peer_version(str(other.get("version") or ""))
    if other.get("role") != "primary":
        _sync_preferred(cfg, other)
        return
    if _decide(cfg, other) == "me":
        cl = peer.make_client(60)
        try:
            _merge_drive(cl, other)
        finally:
            cl.close()
    else:
        done = replication.save_if(lambda c: c["role"] == "primary" and int(c["epoch"]) == int(cfg["epoch"]) and replication.fence_state(c) is None,      # 探っている間に役割・止めが変わっていたら何もしない
                                   {"fence": {"kind": "yield", "common_seq": int(other.get("last_seen_primary_seq") or 0), "winner_epoch": int(other.get("epoch") or 0), "since": time.time()}})
        if done is None:
            return
        logger.warning("相手の世代が高いため、書き込みを止めました")
        cl = peer.make_client()
        try:
            _say_hello(cl)      # 相手が道を持っていなくても動かせるように
        except Exception:  # noqa: BLE001
            pass
        finally:
            cl.close()


def prune_diverged() -> int:
    """負けた側の前の DB（diverged-*）を 30 日で消す。"""
    n = 0
    cut = time.time() - DIVERGED_DAYS * 86400
    for p in replica.rep_dir().glob("diverged-*"):
        try:
            if p.stat().st_mtime < cut:
                shutil.rmtree(p, ignore_errors=True)
                n += 1
        except OSError:
            pass
    return n


def tick() -> None:
    cfg = load()
    if cfg["role"] == "replica":
        _replica_tick(cfg)
    elif cfg["role"] == "primary":
        _rt["was_replica"] = False
        _primary_tick(cfg)


async def loop() -> None:
    last_prune = 0.0
    while True:
        await asyncio.sleep(TICK)
        try:
            await asyncio.to_thread(tick)
            if time.monotonic() - last_prune > 86400 or last_prune == 0.0:
                last_prune = time.monotonic()
                await asyncio.to_thread(prune_diverged)
        except Exception:  # noqa: BLE001
            logger.exception("切り替えの見張りが失敗しました")
