"""Write Coordinator: SQLite・設定ファイルへの永続化を、1 つの係（単一の書き手のスレッド）に通す。ARCHITECTURE 9 章。

- 「大量で取り直せる」書き込み（記事・取得の履歴・下ごしらえ/画像の結果・LLM の回数・API トークンの最終使用）はメモリのバッファに積み、
  既定 30 分ごと（または 1,000 件 / 128MB を超えたとき）に 1 トランザクションでまとめて書く。
- 「利用者の操作」（設定・認証・トークン・好み・メモ・記事の操作）は run() で即時に書く（ただし必ずこの係のスレッドで）。
- WAL の自動 checkpoint は切（wal_autocheckpoint=0）。まとめ書きの直後にだけ checkpoint（PASSIVE→WAL が大きければ TRUNCATE）。
- 未保存のデータを保存済みとして扱わない: 読みはバッファの分も合わせて見せてよいが、effective()/pending_items() の行には _unsaved の印が付き、
  API は persisted:false を返す。ControlDeck への差分は DB にある分だけ（store.changes_persisted）。
- 停止（SIGTERM→lifespan）で shutdown() がバッファを書いてから終わる。
- お休みモード（rest.py）中は、動きに応じて保存を止める。休止中に書いた処理名は rest_writes に残る（診断）。
- バッファ → inflight（保存中）→ DB の順。保存に失敗したら inflight をバッファへ戻し、次の機会に再び書く（消さない）。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import queue
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import datetime, timezone
from pathlib import Path

from noesis.config import data_dir

logger = logging.getLogger("noesis.writer")
STUCK_SECONDS = 120.0      # 呼び出した側がこれだけ待っても返らなければ、書き手の今の仕事とスタックを記録に 1 回出す（2026-12-11 の QNAP の詰まりは原因を残せなかった）

PREP_DONE = 100
TOPICS_MAX = 12
HARD_FACTOR_ITEMS = 5          # 休止中のメモリ保持: 件数の上限の何倍で集めるのを止めるか
HARD_FACTOR_BYTES = 2
WAL_TRUNCATE_BYTES = 32 * 1024 * 1024
# QNAP は checkpoint を、まとめ書きのたびにはしない（WAL がこの大きさになる・この時間がたつ・停止する、のどれか）。同じページ（索引・集計・記録の表）の書き直しが
# WAL に積まれたまま 1 回の checkpoint でまとまり、本体へのページの書き込みが 1 時間あたり半分以下になる。QNAP 以外は従来どおり毎回。
QNAP_CKPT_WAL_BYTES = 64 * 1024 * 1024
QNAP_CKPT_MAX_SECONDS = 6 * 3600
TRIM_SECONDS = 6 * 3600      # 変更の記録（change_log・repl_log）の整理の間隔
DB_WRITE_PREFIXES = ("news.", "auth.", "digest.", "fetchlog.")      # 即時の書き込みのうち、DB（WAL）を動かす処理名
_STOP = object()
_UTC = timezone.utc


class _Buf:
    """まとめ書きを待っているもの。"""

    def __init__(self) -> None:
        self.new: dict[int, object] = {}               # id -> NewsItem（DB に入れていない新しい記事。transient）
        self.updates: dict[str, dict] = {}             # url -> 列の更新（すでに DB にある記事）
        self.update_ids: dict[str, int] = {}
        self.patches: dict[int, dict] = {}             # id -> 部分の更新（下ごしらえ・画像・一言要約）
        self.fetchlog: list[dict] = []
        self.states: dict[str, Callable[[], None]] = {}  # 名前 -> 書く処理（LLM の回数など。後の指定が勝つ）
        self.token_used: dict[int, str] = {}
        self.extractions: dict[int, dict] = {}         # 記事の id -> 要素の取り出し（物・fact。entities.apply_extractions が書く）
        self.event_summaries: dict[int, dict] = {}     # イベントの id -> 要約（events.apply_summaries が書く）。{"tries": 1} は失敗の記録
        self.trend_notes: list[dict] = []              # 「今日の傾向」の解説（trend.save_note が書く）
        self.station_weeks: list[dict] = []            # ニュースステーションの週ごと・分野ごとのまとめ（station.save_weeks が書く）
        self.bodies: dict[int, dict] = {}              # 記事の id -> 本文の取り出しの結果（bodies.apply が書く。state 1 は圧縮した本文・2 は取れない理由）
        self.connectors: list[dict] = []               # connector の結果（文書・辺・Metric。docstore.apply が書く）
        self.translations: dict[int, dict] = {}        # 記事の id -> 機械翻訳（題・概要・本文。translate.apply が書く）
        self.usage: dict[tuple[str, str, int], int] = {}      # (日・種類・点の id) -> 回数（検索で当たった・カードを開いた。mapgrav.apply_usage が書く）
        self.trcache: dict[str, str] = {}              # 文の hash -> 訳（印のまま。translate.apply が書く）
        self.bytes = 0

    def empty(self) -> bool:
        return not (self.new or self.updates or self.patches or self.fetchlog or self.states or self.token_used or self.extractions or self.event_summaries or self.trend_notes or self.station_weeks or self.bodies or self.connectors or self.translations or self.trcache or self.usage)

    def count(self) -> int:
        return len(self.new) + len(self.updates) + len(self.patches) + len(self.fetchlog) + len(self.states) + len(self.token_used) + len(self.extractions) + len(self.event_summaries) + len(self.trend_notes or self.bodies) + len(self.station_weeks) + len(self.connectors) + len(self.translations) + len(self.trcache) + len(self.usage)


def merge_patch(old: dict | None, new: dict) -> dict:
    out = copy.deepcopy(old) if old else {}
    if new.get("set"):
        out.setdefault("set", {}).update(new["set"])
    if new.get("topics"):
        out["topics"] = list(dict.fromkeys([*out.get("topics", []), *new["topics"]]))
    if new.get("tries"):
        out["tries"] = int(out.get("tries", 0)) + int(new["tries"])
    return out


def apply_patch(obj, patch: dict) -> None:
    """NewsItem（ORM でも transient でも）に部分の更新を当てる。"""
    sets = patch.get("set") or {}
    for key, value in sets.items():
        setattr(obj, key, value)
    if patch.get("topics"):
        try:
            have = [t for t in json.loads(obj.topics or "[]") if isinstance(t, str)]
        except ValueError:
            have = []
        obj.topics = json.dumps(list(dict.fromkeys(have + list(patch["topics"])))[:TOPICS_MAX], ensure_ascii=False)
    if patch.get("tries") and "prep_tries" not in sets and (obj.prep_tries or 0) < PREP_DONE:
        obj.prep_tries = (obj.prep_tries or 0) + int(patch["tries"])


def cols(item) -> dict:
    from noesis.db import NewsItem

    return {c.key: getattr(item, c.key) for c in NewsItem.__table__.columns}


def clone(item):
    from noesis.db import NewsItem

    return NewsItem(**cols(item))


def _read_io() -> dict:
    out: dict = {}
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            key, _, value = line.partition(":")
            out[key.strip()] = int(value)
    except (OSError, ValueError):
        pass
    return out


class Coordinator:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._tlock = threading.Lock()
        self.lock = threading.RLock()
        self.buf = _Buf()
        self.inflight = _Buf()
        self._since: float | None = None          # バッファに最初の物が入った時刻（monotonic）
        self._dirty_wal = False
        self._was_rest = False
        self._last_assigned = 0
        self._last_trim = float("-inf")
        self._last_ckpt = time.monotonic()      # 最後に checkpoint した時刻（QNAP の間引き用。起動の時点を起点にする）
        self.last_flush_at: datetime | None = None
        self.last_flush_mono: float | None = None
        self.last_flush_info: dict = {}
        self.flush_history: deque = deque(maxlen=60)
        self.rest_writes: deque = deque(maxlen=100)
        self.writes: Counter = Counter()
        self.failures = 0
        self.last_error = ""
        self.stopped = False
        self._stuck_reported: tuple[str, float] | None = None
        self.current: tuple[str, float] | None = None      # 書き手が今やっている仕事の名前と始めた時刻（停止が間に合わないとき、理由を記録に出す）

    # ---- スレッド ----

    def _ensure(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._tlock:
            if self._thread is None or not self._thread.is_alive():
                self.stopped = False
                self._thread = threading.Thread(target=self._loop, name="noesis-writer", daemon=True)
                self._thread.start()

    def on_writer(self) -> bool:
        return threading.current_thread() is self._thread

    def run(self, name: str, fn: Callable, *, user: bool = True):
        """fn を書き手のスレッドで実行して結果を返す（即時の書き込み）。書き手の中から呼ばれたらそのまま実行。"""
        if self.on_writer():
            return self._exec(name, fn, user)
        self._ensure()
        fut: Future = Future()
        self._q.put((name, fn, user, fut))
        try:
            return fut.result(timeout=STUCK_SECONDS)
        except FuturesTimeout:
            self._report_stuck(name)
            return fut.result()

    def _report_stuck(self, waiting: str) -> None:
        """書き手が長く返らないときの手がかり: 今の仕事・経過・列の長さ・書き手の糸のスタック。同じ仕事では 1 回だけ。"""
        import sys
        import traceback

        cur = self.current
        key = (cur[0], cur[1]) if cur else None
        if key is not None and key == self._stuck_reported:
            return
        self._stuck_reported = key
        th = self._thread
        frame = sys._current_frames().get(th.ident) if th is not None and th.ident else None  # noqa: SLF001
        stack = "".join(traceback.format_stack(frame)[-12:]) if frame is not None else "（書き手の糸がありません）"
        logger.warning("書き手が %d 秒以上返りません: 待っている仕事 %s・今の仕事 %s（%s 秒）・列 %d 件\n%s", int(STUCK_SECONDS), waiting,
                       cur[0] if cur else "なし", int(time.monotonic() - cur[1]) if cur else 0, self._q.qsize(), stack)

    def _exec(self, name: str, fn: Callable, user: bool):
        from noesis import rest

        self.writes[name] += 1
        if rest.active():
            self.rest_writes.append({"at": datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "name": name, "user": bool(user)})
        self.current = (name, time.monotonic())
        try:
            result = fn()
        finally:
            self.current = None
        if name.startswith(DB_WRITE_PREFIXES) and not self.stopped:      # DB を書いた処理だけ、WAL を checkpoint する機会（次の間隔）を作る
            if self._since is None:
                self._since = time.monotonic()
            self._dirty_wal = True
        return result

    def _poke(self) -> None:
        self._ensure()
        self._q.put(("poke", None, True, None))

    def _timeout(self) -> float | None:
        from noesis import rest

        cfg = self.config()
        waits: list[float] = []
        if self._since is not None and (not self.buf.empty() or self._dirty_wal):
            waits.append(max(0.5, self._since + cfg["flush_seconds"] - time.monotonic()))
        if self._was_rest or rest.active():
            end = rest.next_end(rest.config(), rest.now())
            if end is not None:
                waits.append(max(0.5, (end - rest.now()).total_seconds() + 1))
        return min(waits) if waits else None

    def _loop(self) -> None:
        while True:
            try:
                job = self._q.get(timeout=self._timeout())
            except queue.Empty:
                job = None
            if job is _STOP:
                self._fail_pending()
                return
            if job is not None and job[3] is not None:
                name, fn, user, fut = job
                try:
                    fut.set_result(self._exec(name, fn, user))
                except BaseException as exc:  # noqa: BLE001 - 呼んだ側へ返す
                    fut.set_exception(exc)
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                logger.exception("まとめ書きの確認に失敗しました")

    def _fail_pending(self) -> None:
        """停止のあとに残った仕事は、待っている呼び手が永久に待たないよう、失敗で返す。"""
        while True:
            try:
                job = self._q.get_nowait()
            except queue.Empty:
                return
            if job is not _STOP and job is not None and job[3] is not None:
                job[3].set_exception(RuntimeError("停止中のため書けません"))

    # ---- 設定 ----

    def config(self) -> dict:
        try:
            from noesis import settings

            s = settings.load().get("storage", {})
        except Exception:  # noqa: BLE001
            s = {}
        return {"flush_seconds": int(s.get("flush_minutes", 30)) * 60, "max_items": int(s.get("max_items", 1000)),
                "max_bytes": int(s.get("max_mb", 128)) * 1024 * 1024}

    # ---- まとめ書きの判定 ----

    def over_limit(self) -> bool:
        cfg = self.config()
        return self.buf.count() >= cfg["max_items"] or self.buf.bytes >= cfg["max_bytes"]

    def memory_full(self) -> bool:
        """休止中のメモリ保持で、安全の上限（件数・容量の数倍）に達したか。達したら集めるのを止める。"""
        cfg = self.config()
        return self.buf.count() >= cfg["max_items"] * HARD_FACTOR_ITEMS or self.buf.bytes >= cfg["max_bytes"] * HARD_FACTOR_BYTES

    def _tick(self) -> None:
        from noesis import rest

        st = rest.state()
        if self._was_rest and not st["active"]:
            self._was_rest = False
            if not self.buf.empty() or self._dirty_wal:
                self._flush("rest_end")
            return
        self._was_rest = st["active"]
        if self.buf.empty() and not self._dirty_wal:
            return
        cfg = self.config()
        limit = self.over_limit()
        if st["active"]:
            if st["mode"] == "flush_at_limit" and limit:
                self._flush("limit")
            return          # keep_memory・stop_all は休止が終わるまで書かない
        if limit:
            self._flush("limit")
        elif self._since is not None and time.monotonic() - self._since >= cfg["flush_seconds"]:
            self._flush("interval")

    # ---- 積む（メモリだけ。ここでは書かない） ----

    def _touch(self, nbytes: int = 0) -> None:
        with self.lock:
            self.buf.bytes += nbytes
            if self._since is None:
                self._since = time.monotonic()
        self._poke()

    def stage_fetchlog(self, rows: list[dict]) -> None:
        if not rows:
            return
        with self.lock:
            self.buf.fetchlog.extend(rows)
        self._touch(200 * len(rows))

    def stage_usage(self, day: str, kind: str, ids: list[int]) -> None:
        """点の使われ方（検索で当たった・カードを開いた）をメモリで数える。まとめ書きで日ごとの集計の表へ足す。"""
        with self.lock:
            for i in ids:
                k = (day, kind, int(i))
                self.buf.usage[k] = self.buf.usage.get(k, 0) + 1
        self._touch(40 * len(ids))

    def stage_state(self, key: str, fn: Callable[[], None]) -> None:
        with self.lock:
            self.buf.states[key] = fn
        self._touch(100)

    def stage_extraction(self, article_id: int, data: dict) -> None:
        """要素の取り出し（entities・facts）を積む。同じ記事は後の分が勝つ。"""
        with self.lock:
            self.buf.extractions[article_id] = data
        self._touch(300 + 150 * (len(data.get("entities", [])) + len(data.get("facts", []))))

    def stage_event_summary(self, event_id: int, data: dict) -> None:
        """イベントの要約（または失敗の記録 {"tries": 1}）を積む。成功した要約は、失敗の記録より後でも先でも残る。"""
        with self.lock:
            old = self.buf.event_summaries.get(event_id) or {}
            merged = {**old, **data}
            if "tries" in old and "tries" in data:
                merged["tries"] = int(old["tries"]) + int(data["tries"])
            self.buf.event_summaries[event_id] = merged
        self._touch(300 + len(str(data.get("summary", ""))))

    def pending_event_summary(self, event_id: int) -> dict | None:
        with self.lock:
            return self.buf.event_summaries.get(event_id) or self.inflight.event_summaries.get(event_id)

    def stage_trend_note(self, note: dict) -> None:
        with self.lock:
            self.buf.trend_notes.append(note)
        self._touch(500 + len(str(note)))

    def pending_trend_notes(self) -> list[dict]:
        with self.lock:
            return [*self.inflight.trend_notes, *self.buf.trend_notes]

    def stage_station_week(self, row: dict) -> None:
        """ニュースステーションの 1 分野・1 週のまとめを積む（同じ（week, field_id）は後の分が勝つ）。"""
        with self.lock:
            self.buf.station_weeks = [r for r in self.buf.station_weeks if (r["week"], r["field_id"]) != (row["week"], row["field_id"])] + [row]
        self._touch(800 + len(str(row)))

    def pending_station_weeks(self) -> list[dict]:
        with self.lock:
            merged = {(r["week"], r["field_id"]): r for r in [*self.inflight.station_weeks, *self.buf.station_weeks]}
            return list(merged.values())

    def stage_body(self, item_id: int, rec: dict) -> None:
        """本文の取り出しの結果を積む（{"state": 1|2, "body": 圧縮した本文, "raw_len", "reason", "at"}）。記事の body_state の印も一緒に積む。"""
        with self.lock:
            self.buf.bodies[item_id] = rec
        self.patch_item(item_id, set={"body_state": rec["state"]})
        self._touch(len(rec.get("body") or b"") + 100)

    def has_unsaved_body(self, item_id: int) -> bool:
        with self.lock:
            return any(item_id in b.bodies for b in (self.inflight, self.buf))

    def bodies_today(self, since: datetime) -> int:
        """まだ書いていない本文の試行（成功・失敗とも）のうち、since 以降の数（1 日の上限の数え）。"""
        with self.lock:
            return sum(1 for b in (self.inflight, self.buf) for r in b.bodies.values() if r["at"] >= since)

    def stage_translation(self, item_id: int, rec: dict, cache: dict[str, str] | None = None) -> None:
        """機械翻訳の結果（{"kind", "engine", "title_ja", "summary_ja", "summary_src", "summary_state", "body_ja", "n_units", "n_fail", "at"}）と、訳した文の覚えを積む。
        同じ記事は、あとから来た項目だけを上書きする（題・概要を先に、本文をあとで足す）。高品質（hq）の訳は軽いエンジンで上書きしない。"""
        with self.lock:
            old = self.buf.translations.get(item_id) or {}
            if old.get("kind") == "hq" and rec.get("kind") != "hq":
                keep = old
            else:
                keep = {**old, **{k: v for k, v in rec.items() if v is not None}}
                for k in ("add_units", "add_fail"):
                    keep[k] = int(old.get(k, 0)) + int(rec.get(k, 0))
            self.buf.translations[item_id] = keep
            if cache:
                self.buf.trcache.update(cache)
        self._touch(300 + len(rec.get("body_ja") or "") * 3 + len(rec.get("summary_ja") or "") * 3 + sum(len(v) * 3 + 60 for v in (cache or {}).values()))

    def pending_translation(self, item_id: int) -> dict | None:
        with self.lock:
            return self.buf.translations.get(item_id) or self.inflight.translations.get(item_id)

    def pending_trcache(self, keys: list[str]) -> dict[str, str]:
        """まだ書いていない文の覚え（読みはバッファの分も見る）。"""
        with self.lock:
            return {k: v for k in keys if (v := self.buf.trcache.get(k, self.inflight.trcache.get(k))) is not None}

    def translations_today(self, since: datetime) -> int:
        """まだ書いていない本文の翻訳のうち、since 以降の数（1 日の上限の数え）。"""
        with self.lock:
            return sum(1 for b in (self.inflight, self.buf) for r in b.translations.values() if r.get("body_ja") and r.get("body_at") and r["body_at"] >= since)

    def stage_connector(self, batch: dict) -> None:
        """connector の結果（{connector, docs, links, metrics}）を積む。まとめ書きの 1 トランザクションで文書・辺・Metric になる（docstore.apply）。"""
        with self.lock:
            self.buf.connectors.append(batch)
        self._touch(300 + 400 * len(batch.get("docs", [])) + 200 * (len(batch.get("metrics", [])) + len(batch.get("links", []))))

    def pending_connector_docs(self) -> int:
        with self.lock:
            return sum(len(b.get("docs", [])) for buf in (self.inflight, self.buf) for b in buf.connectors)

    def stage_token_used(self, token_id: int, at: str) -> None:
        with self.lock:
            self.buf.token_used[token_id] = at
        self._touch(50)

    def patch_item(self, item_id: int, *, set: dict | None = None, topics: list[str] | None = None, tries: int = 0) -> None:  # noqa: A002
        patch = {"set": dict(set or {}), "topics": list(topics or []), "tries": tries}
        with self.lock:
            rec = self.buf.new.get(item_id)
            if rec is not None:
                apply_patch(rec, patch)
            else:
                self.buf.patches[item_id] = merge_patch(self.buf.patches.get(item_id), patch)
        self._touch(200 + sum(len(str(v)) for v in patch["set"].values()))

    # ---- 読み（バッファの分を重ねる） ----

    def pending_items(self) -> list:
        with self.lock:
            rows = [*self.inflight.new.values(), *self.buf.new.values()]
        out = []
        for r in rows:
            c = clone(r)
            c._unsaved = True
            for col in ("published_at", "fetched_at"):      # DB から読んだ行と同じ（時刻は UTC の naive）に揃える
                v = getattr(c, col)
                if v is not None and v.tzinfo is not None:
                    setattr(c, col, v.astimezone(_UTC).replace(tzinfo=None))
            out.append(c)
        for c in out:
            self._overlay(c, skip_new=True)
        return out

    def _overlay(self, item, *, skip_new: bool = False) -> bool:
        """DB の行（のコピー）に、まだ書いていない更新・部分の更新を重ねる。重ねたら True。"""
        hit = False
        with self.lock:
            for b in (self.inflight, self.buf):
                if item.url in b.updates:
                    for k, v in b.updates[item.url].items():
                        setattr(item, k, v)
                    hit = True
                if item.id in b.patches:
                    apply_patch(item, b.patches[item.id])
                    hit = True
        return hit

    def effective(self, row):
        """DB から読んだ行。未保存の更新があれば、重ねたコピー（_unsaved）を返す。無ければそのまま。"""
        with self.lock:
            touched = any(row.url in b.updates or row.id in b.patches for b in (self.inflight, self.buf))
        if not touched:
            return row
        c = clone(row)
        self._overlay(c)
        c._unsaved = True
        return c

    def has_pending_id(self, item_id: int) -> bool:
        with self.lock:
            return item_id in self.buf.new or item_id in self.inflight.new

    def pending_fetchlog(self) -> list[dict]:
        with self.lock:
            return [*self.inflight.fetchlog, *self.buf.fetchlog]

    def pending_by_source(self) -> Counter:
        c: Counter = Counter()
        for r in self.pending_items():
            c[r.source_key] += 1
        return c

    def usual_flush_ms(self) -> int:
        """最近のまとめ書き（記事を保存した回だけ・10 回まで）の時間の中央値。5 回たまるまでは 0（入れ替えの直後の 1 回だけの重い片付けで知らせない）。"""
        ms = sorted([i["ms"] for i in list(self.flush_history) if i["ok"] and i["items"] and i["reason"] != "shutdown"][-10:])
        return int(ms[len(ms) // 2]) if len(ms) >= 5 else 0

    def counts(self) -> dict:
        with self.lock:
            b = self.buf
            return {"items": len(b.new), "updates": len(b.updates), "patches": len(b.patches), "fetchlog": len(b.fetchlog),
                    "states": len(b.states), "extractions": len(b.extractions), "bodies": len(b.bodies), "connectors": len(b.connectors), "translations": len(b.translations), "total": b.count(), "bytes": b.bytes, "inflight": self.inflight.count()}

    def status(self) -> dict:
        """未書き出しの量と最後に書いた時刻（状態の API・診断・画面）。読むだけ。bytes は見積り（積むときの概算）。
        next_flush_at は、いま積んだ分がある場合の予定（無ければ None）。休止中の動きは rest を見る。"""
        from datetime import timedelta

        cfg = self.config()
        with self.lock:
            unsaved = {"total": self.buf.count() + self.inflight.count(), "bytes": self.buf.bytes + self.inflight.bytes, "inflight": self.inflight.count(),
                       "oldest_seconds": int(time.monotonic() - self._since) if self._since is not None else 0}
            since = self._since
        nxt = None
        if since is not None:
            left = max(0.0, since + cfg["flush_seconds"] - time.monotonic())
            nxt = (datetime.now(_UTC) + timedelta(seconds=left)).strftime("%Y-%m-%dT%H:%M:%SZ")
        last = self.last_flush_info or {}
        return {"unsaved": unsaved, "last_flush_at": self.last_flush_at.strftime("%Y-%m-%dT%H:%M:%SZ") if self.last_flush_at else None,
                "last_flush_reason": last.get("reason", ""), "last_flush_write_bytes": int(last.get("write_bytes", 0)), "next_flush_at": nxt,
                "interval_minutes": cfg["flush_seconds"] // 60, "limits": {"items": cfg["max_items"], "mb": cfg["max_bytes"] // (1024 * 1024)},
                "failures": self.failures, "current": self._current_info(), "queued": self._q.qsize()}

    def _current_info(self) -> dict | None:
        cur = self.current
        return {"name": cur[0], "seconds": int(time.monotonic() - cur[1])} if cur else None

    def unsaved_total(self) -> int:
        with self.lock:
            return self.buf.count() + self.inflight.count()

    def has_unsaved(self, item_id: int) -> bool:
        with self.lock:
            return any(item_id in b.new or item_id in b.patches for b in (self.inflight, self.buf))

    def allocate_id(self) -> int:
        from sqlalchemy import func, select

        from noesis import db as news_db
        from noesis.db import NewsItem

        with news_db.session() as db:
            top = db.scalar(select(func.max(NewsItem.id))) or 0
        with self.lock:
            self._last_assigned = max(self._last_assigned, top) + 1
            return self._last_assigned

    # ---- 保存 ----

    def flush(self, reason: str = "manual") -> dict:
        """いまあるバッファをすぐ書く（手動・停止・利用者の操作）。休止中でも書く（呼んだ処理名は記録される）。"""
        return self.run(f"flush:{reason}", lambda: self._flush(reason), user=reason in ("manual", "action", "shutdown"))

    def _flush(self, reason: str) -> dict:
        from noesis import auth, db as news_db, fetchlog, store

        started = time.monotonic()
        io0 = _read_io()
        with self.lock:
            snap, self.buf = self.buf, _Buf()
            # 2 回続けて失敗したときのために、inflight に前の分が残っていれば足す
            if not self.inflight.empty():
                self._absorb(snap, self.inflight)
            self.inflight = snap
            self._since = None
        info = {"at": datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "reason": reason, "items": len(snap.new), "updates": len(snap.updates),
                "patches": len(snap.patches), "fetchlog": len(snap.fetchlog), "ok": True, "error": ""}
        if snap.empty():
            with self.lock:
                self.inflight = _Buf()
        else:
            try:
                with news_db.session() as db:
                    gained = store.apply_staged(db, list(snap.new.values()), snap.updates, snap.patches)
                    if snap.extractions:
                        from noesis import entities

                        # 取り出しの 1 件の不具合で、まとめ書き全体（新着の記事の保存）を止めない（2026-12-05 QNAP: 144 回続けて失敗し、
                        # 新着がメモリに溜まったまま保存されなかった）。入れ子のトランザクションで囲み、失敗したら取り出しの分だけ戻して記録する
                        try:
                            with db.begin_nested():
                                entities.apply_extractions(db, snap.extractions)
                        except Exception as exc:  # noqa: BLE001
                            logger.exception("取り出しの保存に失敗したので、この回の取り出し %d 件を見送ります（記事の保存は続けます）", len(snap.extractions))
                            info["extract_skipped"] = len(snap.extractions)
                            info["extract_error"] = f"{type(exc).__name__}: {exc}"[:300]
                            snap.extractions = {}
                    if snap.bodies:
                        from noesis import bodies

                        bodies.apply(db, snap.bodies)
                    if snap.translations or snap.trcache:
                        from noesis import translate

                        translate.apply(db, snap.translations, snap.trcache)
                    if snap.usage:
                        from noesis import mapgrav

                        mapgrav.apply_usage(db, snap.usage)
                    if snap.fetchlog:
                        fetchlog.record(db, snap.fetchlog, commit=False)
                    from noesis import docstore

                    if snap.connectors:      # connector の結果（論文・リポジトリ・モデル・L0 の URL・Metric）と、昇格の規則
                        docstore.apply(db, snap.connectors)
                    tiered = set(snap.bodies) | set(snap.extractions) | {i for i, p in snap.patches.items() if "extract_v" in (p.get("set") or {})}
                    if tiered:      # ニュースの文書の段（本文を取り出せた→L2・要素の取り出しが済んだ→L3）
                        docstore.news_tiers(db, sorted(tiered))
                    if snap.event_summaries:
                        from noesis import events as events_mod

                        events_mod.apply_summaries(db, snap.event_summaries)
                    if snap.trend_notes:
                        from noesis import trend

                        trend.save_notes(db, snap.trend_notes)
                    if snap.station_weeks:
                        from noesis import station

                        station.save_weeks(db, snap.station_weeks)
                    if snap.new or gained or snap.fetchlog:      # 分析の集計の表へ、増えた分だけを同じトランザクションで足す
                        from noesis import analytics

                        analytics.apply(db, list(snap.new.values()), gained, snap.fetchlog)
                    from noesis import events as events_mod

                    touched = set(snap.new) | set(snap.extractions)
                    if touched:      # 新しい記事・物の取り出しが保存された記事を、前後 48 時間の記事と見比べてイベントへ（同じトランザクション）
                        events_mod.update(db, touched)
                    if snap.new or snap.updates:
                        from noesis import channels

                        store.prune(db, channels.load()["archive_keep"], commit=False)
                        if time.monotonic() - self._last_trim > TRIM_SECONDS:      # 記録の表の全件を見るので、まとめ書きのたびには行わない
                            from noesis import changes, replication

                            changes.trim(db)      # 古い削除の印（同期の tombstone）を片付ける
                            replication.trim(db)      # 写しが受け取り終えた記録と、古い墓標。floor より古い写しは全部の取り直し
                            events_mod.trim_keys(db)
                            self._last_trim = time.monotonic()
                        from noesis import jobs

                        jobs.trim(db)      # 終わって 30 日たった仕事
                        events_mod.cleanup(db)
                    db.commit()
                from noesis import analytics

                analytics.bump()
                for fn in snap.states.values():
                    fn()
                if snap.token_used:
                    auth.apply_token_used(snap.token_used)
                with self.lock:
                    self.inflight = _Buf()
            except Exception as exc:  # noqa: BLE001 - 消さずに戻して、次の機会に書く
                logger.exception("まとめ書きに失敗しました（バッファは残します）")
                self.failures += 1
                self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                info.update(ok=False, error=self.last_error)
                with self.lock:
                    back, self.inflight = self.inflight, _Buf()
                    self._absorb(self.buf, back)
                    self._since = time.monotonic()
        info["checkpoint"] = self._checkpoint(force=reason == "shutdown") if info["ok"] else {}
        self._dirty_wal = False
        io1 = _read_io()
        info["ms"] = int((time.monotonic() - started) * 1000)
        if not snap.empty():
            from noesis import loadlog

            loadlog.note_op("flush", time.monotonic() - started)      # 1 時間あたりの書き込みの表（loadlog.io_hourly）に、まとめ書きの回数と時間を残す
        info["write_bytes"] = max(0, io1.get("write_bytes", 0) - io0.get("write_bytes", 0))
        if info["ok"]:
            self.last_flush_at = datetime.now(_UTC)
            self.last_flush_mono = time.monotonic()
        self.last_flush_info = info
        self.flush_history.append(info)
        from noesis import metrics

        metrics.note_flush(info)
        return info

    def _absorb(self, into: _Buf, older: _Buf) -> None:
        """older（先に積んだ分）を into（あとの分）の下に入れる。同じ物はあとの分が勝つ。"""
        for k, v in older.new.items():
            into.new.setdefault(k, v)
        for url, f in older.updates.items():
            into.updates[url] = {**f, **into.updates.get(url, {})}
            into.update_ids.setdefault(url, older.update_ids.get(url, 0))
        for i, p in older.patches.items():
            into.patches[i] = merge_patch(p, into.patches[i]) if i in into.patches else p
        into.fetchlog[:0] = older.fetchlog
        for k, v in older.states.items():
            into.states.setdefault(k, v)
        for k, v in older.extractions.items():
            into.extractions.setdefault(k, v)
        for k, v in older.event_summaries.items():
            into.event_summaries.setdefault(k, v)
        into.trend_notes[:0] = older.trend_notes
        into.station_weeks[:0] = [r for r in older.station_weeks if (r["week"], r["field_id"]) not in {(x["week"], x["field_id"]) for x in into.station_weeks}]
        into.connectors[:0] = older.connectors
        for k, v in older.bodies.items():
            into.bodies.setdefault(k, v)
        for k, v in older.translations.items():
            merged = {**v, **into.translations[k]} if k in into.translations else v
            if k in into.translations:
                for f in ("add_units", "add_fail"):
                    merged[f] = int(v.get(f, 0)) + int(into.translations[k].get(f, 0))
            into.translations[k] = merged
        for k, v in older.trcache.items():
            into.trcache.setdefault(k, v)
        for k, v in older.usage.items():
            into.usage[k] = into.usage.get(k, 0) + v
        for k, v in older.token_used.items():
            into.token_used.setdefault(k, v)
        into.bytes += older.bytes

    def _checkpoint(self, force: bool = False) -> dict:
        """PASSIVE。WAL がまだ大きければ TRUNCATE。QNAP は force（停止）でなければ、WAL が大きいか前の checkpoint から時間がたったときだけ。"""
        from sqlalchemy import text

        from noesis import auth, db as news_db
        from noesis.config import platform

        out: dict = {}
        try:
            wal = Path(str(news_db.path()) + "-wal")
            if not wal.exists():
                return {"skipped": "wal なし"}
            if not force and platform() == "qnap":
                age = time.monotonic() - self._last_ckpt
                if wal.stat().st_size < QNAP_CKPT_WAL_BYTES and age < QNAP_CKPT_MAX_SECONDS:
                    return {"skipped": "QNAP: WAL が小さい・前の checkpoint から間もない"}
            self._last_ckpt = time.monotonic()
            with news_db.engine().connect() as conn:
                row = conn.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                out["passive"] = list(row) if row else []
            size = wal.stat().st_size if wal.exists() else 0
            if size > WAL_TRUNCATE_BYTES or (out["passive"] and out["passive"][0] == 1):
                with news_db.engine().connect() as conn:
                    row = conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    out["truncate"] = list(row) if row else []
            del text
        except Exception:  # noqa: BLE001
            logger.exception("checkpoint に失敗しました")
        try:
            auth.checkpoint()
        except Exception:  # noqa: BLE001
            logger.exception("認証 DB の checkpoint に失敗しました")
        return out

    def checkpoint_if_large(self) -> None:
        """WAL が大きいとき（大量の作り直しの途中）だけ checkpoint（書き手のスレッドから）。ふだんのまとめ書きの checkpoint はそのまま。"""
        try:
            from noesis import db as news_db

            wal = Path(str(news_db.path()) + "-wal")
            if wal.exists() and wal.stat().st_size > WAL_TRUNCATE_BYTES:
                self._checkpoint()
        except OSError:
            pass

    def shutdown(self, timeout: float = 10.0) -> dict:
        """停止: バッファを書いて、WAL を空にして、スレッドを止める。

        書き手が長い仕事（SQLite の 1 トランザクション）の最中なら、timeout 秒まで待つ。間に合わなければ、理由を記録に出して諦める
        （途中のトランザクションは SQLite が戻す・バッファの分は次回の取得で取り直す）。systemd の TimeoutStopSec 内に必ず止めるため。
        """
        info: dict = {}
        if self._thread is not None and self._thread.is_alive():
            fut: Future = Future()
            self._q.put(("flush:shutdown", lambda: self._final(), True, fut))
            try:
                info = fut.result(timeout=timeout)
            except FuturesTimeout:
                cur = self.current
                from noesis import logbuf

                logbuf.stop_note("停止時の保存が %.0f 秒で終わりませんでした: 書き手は %s を実行中（%.0f 秒）・未保存のバッファ %d 件。SQLite の未確定の書き込みは戻ります"
                                 % (timeout, cur[0] if cur else "?", time.monotonic() - cur[1] if cur else 0, self.buf.count()))
            except Exception:  # noqa: BLE001
                logger.exception("停止時の保存に失敗しました")
            self._q.put(_STOP)
            self._thread.join(timeout=0.5)
        elif not self.buf.empty():
            info = self._final()
        self.stopped = True
        return info

    def _final(self) -> dict:
        info = self._flush("shutdown")
        try:
            from sqlalchemy import text  # noqa: F401

            from noesis import db as news_db

            if Path(str(news_db.path()) + "-wal").exists():
                with news_db.engine().connect() as conn:
                    conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:  # noqa: BLE001
            logger.exception("停止時の checkpoint に失敗しました")
        return info


# ---- ファイルの書き込み（設定・秘密など。書き手のスレッドで） ----

def write_file(path: Path, data: str | bytes, *, name: str = "file", mode: int = 0o600, user: bool = True, durable: bool = False) -> None:
    """tmp に書いて置き換える（途中で止まっても半端なファイルを残さない）。この関数は書き手のスレッドで**すぐ**書く（まとめ書きに載せない）。
    durable=True は、置き換えの前にファイルを fsync し、置き換えのあとに置き場も fsync する（電源断・強制終了の直後でも残す。1 回限りの番号など、失うと困る小さいファイル用）。"""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    path = Path(path)

    def do() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:      # 中身が同じなら書かない（まとめ書きのたびに、変わっていない状態ファイルを書き直さない。QNAP の書き込みを減らす）
            if path.stat().st_size == len(raw) and path.read_bytes() == raw:
                return
        except OSError:
            pass
        tmp = path.with_suffix(path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(tmp, path)
        if durable:
            dfd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        from noesis import filecache

        filecache.drop(path)      # 設定の覚え（filecache）を捨てる。次の読みで読み直す

    run(name, do, user=user)


# ---- 現在の data_dir の係 ----

_coords: dict[str, Coordinator] = {}
_clock = threading.Lock()


def get() -> Coordinator:
    key = str(data_dir())
    with _clock:
        found = _coords.get(key)
        if found is None:
            found = _coords[key] = Coordinator(Path(key))
        return found


def run(name: str, fn: Callable, *, user: bool = True):
    return get().run(name, fn, user=user)


def flush(reason: str = "manual") -> dict:
    return get().flush(reason)


def shutdown() -> dict:
    return get().shutdown()


def forget_all() -> None:
    """試験の後始末: 書き手のスレッドを止め、バッファは捨てる。"""
    with _clock:
        coords = list(_coords.values())
        _coords.clear()
    for c in coords:
        if c._thread is not None and c._thread.is_alive():  # noqa: SLF001
            c._q.put(_STOP)  # noqa: SLF001
            c._thread.join(timeout=5)  # noqa: SLF001
