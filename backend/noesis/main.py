"""Noesisの FastAPI アプリ（1 プロセス: API・画面の配信・取得の見張り）。画面は frontend/dist（./hub.sh build）。"""
from __future__ import annotations

import asyncio
import gzip
import logging
import mimetypes
import os
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response

from noesis import replication
from noesis import __version__, backup_router, config, memtrim, analysis, autoupdate, maintenance, migration, migration_router, route_map_api, analytics, analytics_router, auth, auth_router, diag_router, entities_router, events_router, station_router, connectors_router, retrieval_router, things_router, watch_router, translate_router, kg_router, link_router, atlas_router, board, board_router, skills_router, knowledge_router, load_router, peer, peer_router, replica, replication_router, replication_ops, replication_switch, qnap_machine, qnap_router, loadlog, discovery, logbuf, metrics, router, service, settings, update_router, updater, writer

logger = logging.getLogger("noesis.main")


async def sampler() -> None:
    """5 分ごとに、プロセスの I/O・CPU・メモリを 1 点とる（診断。読むだけ）。日が変わったら前日の要約を 1 回だけ保存する。"""
    while True:
        try:
            await asyncio.to_thread(metrics.sample)
            await asyncio.to_thread(metrics.flush_daily)
        except Exception:  # noqa: BLE001
            logger.exception("診断の数値をとれませんでした")
        await asyncio.sleep(metrics.SAMPLE_SECONDS)


async def _analytics_ready() -> None:
    """起動の後、集計の表が無い（初回・移行）なら作る。失敗しても API は動く（読むとき再び試す）。"""
    if replication.is_replica():      # 写しは集計を作らない（正本が作ったものを写す）
        return
    try:
        await asyncio.to_thread(analytics.ensure)
    except Exception:  # noqa: BLE001
        logger.exception("分析の集計の表を用意できませんでした")


async def _tiers_ready() -> None:
    """起動の後、既存のニュースの文書を L1〜L3 の段に当てはめる（冪等。済んでいれば何も上がらない）。失敗しても API は動く。"""
    from noesis import db as news_db, docstore

    if replication.is_replica():
        return

    def do() -> int:
        with news_db.session() as db:
            n = docstore.migrate(db)
            db.commit()
            return n

    try:
        await asyncio.to_thread(writer.run, "news.tiers", do, user=False)
    except Exception:  # noqa: BLE001
        logger.exception("文書の段の移行に失敗しました")


@asynccontextmanager
async def lifespan(app: FastAPI):
    memtrim.install_executor(asyncio.get_running_loop())      # QNAP は線程池を絞る（スレッドが少ないほど arena の保持が減る）
    await asyncio.to_thread(replica.boot)      # 写しの差し替えの途中で止まっていたら揃える・前の版の peer のつなぎを新しい同期へ移す（DB を開く前。replication.json を最初に読む）
    applied = await asyncio.to_thread(migration.apply_pending)      # 取り込みの予約があれば、DB を開く前に適用する（ARCHITECTURE 14.5）
    if applied is not None:
        logger.warning("データの取り込み: %s", {k: applied.get(k) for k in ("ok", "backup", "error")})
    logbuf.install(file_log=bool(settings.load()["storage"]["log_file"]))
    metrics.sample()
    token = await asyncio.to_thread(auth.ensure_setup_token)
    if token:      # 番号そのものはログに出さない（置き場のファイルと、QPKG なら QTS のシステムのログで見る）
        logger.warning("最初の管理者を作るには一回限りの番号が要ります（データの置き場の %s）", auth.SETUP_TOKEN_FILE)
    tasks = [asyncio.create_task(sampler()), asyncio.create_task(_analytics_ready()), asyncio.create_task(_tiers_ready())]
    if os.environ.get("NOESIS_AUTO") != "0":
        tasks.append(asyncio.create_task(service.news_loop()))
        tasks.append(asyncio.create_task(updater.loop()))
        tasks.append(asyncio.create_task(autoupdate.loop()))      # 新しい版を、暇なときに自動で入れる（docs/UPDATE.md）
        tasks.append(asyncio.create_task(maintenance.loop()))
        tasks.append(asyncio.create_task(analysis.loop()))      # 推論 PC のモデルが空いたとき、取り出しをまとめて（ゲートウェイが使える環境だけ動く）
    if os.environ.get("NOESIS_AUTO") != "0" or os.environ.get("NOESIS_PEER_LOOPS") == "1":      # 負荷の計測と相手との同期（試験では動かさない。2 つ起こす実機の確かめだけ NOESIS_PEER_LOOPS=1）
        tasks.append(asyncio.create_task(loadlog.loop()))
        tasks.append(asyncio.create_task(peer.loop()))
        tasks.append(asyncio.create_task(replication_switch.loop()))      # 予定した切り替え・自動の昇格・戻ったときの突き合わせ・好みの正本へ戻す（段 R3）
        tasks.append(asyncio.create_task(replica.loop()))      # 写しのニュースの DB を 15 秒ごとに正本へ追いつかせる（写しでなければ何もしない）
        tasks.append(asyncio.create_task(qnap_machine.loop()))
        tasks.append(asyncio.create_task(board.reaper_loop()))      # 掲示板の期限切れの取得を回収（正本だけ・回収する物が無ければ書かない）
    udp = await discovery.start()
    try:
        yield
    finally:
        if udp is not None:
            udp.close()
        for task in tasks:
            task.cancel()
        # 取り消しに応えない背景のタスクがあっても、最長 5 秒で先へ進む（止まらないものは名前を記録に出す）
        _done, pending = await asyncio.wait(tasks, timeout=5)
        for task in pending:
            logbuf.stop_note(f"停止の合図に応えない背景のタスク: {task.get_coro()}")
        # 正常な停止（SIGTERM など）: バッファを書いてから終わる。直前の負荷の点も積んでおく（SIGTERM のときは必ず書き出す）
        try:
            loadlog.stage()
        except Exception:  # noqa: BLE001
            logger.exception("停止時の負荷の記録の積み込みに失敗しました")
        info = await asyncio.to_thread(writer.shutdown)
        logger.info("停止: 未保存の分を保存しました %s", {k: info.get(k) for k in ("items", "updates", "patches", "fetchlog", "ok")} if info else "（なし）")


def web_dir() -> Path | None:
    """build した画面の置き場（NOESIS_WEB か、リポジトリの frontend/dist）。index.html が無ければ None（API だけで動く）。"""
    raw = os.environ.get("NOESIS_WEB", "").strip()
    root = Path(raw).expanduser() if raw else Path(__file__).resolve().parents[2] / "frontend" / "dist"
    root = root.resolve()
    return root if (root / "index.html").is_file() else None


_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}


_GZ_ASSETS: dict[tuple[str, int, int], bytes] = {}
_GZ_TYPES = {".js", ".css", ".svg", ".json", ".html", ".txt", ".map"}


def _gz_asset(target: Path) -> bytes | None:
    """build のファイル（ハッシュつきで変わらない）の gzip を、最初に要るときに 1 回だけ作ってメモリに持つ。画像・フォントなど元から圧縮済みのものは対象外（None）。"""
    if target.suffix.lower() not in _GZ_TYPES:
        return None
    try:
        st = target.stat()
    except OSError:
        return None
    key = (str(target), st.st_mtime_ns, st.st_size)
    got = _GZ_ASSETS.get(key)
    if got is None:
        if len(_GZ_ASSETS) > 64:
            _GZ_ASSETS.clear()
        got = _GZ_ASSETS[key] = gzip.compress(target.read_bytes(), 9, mtime=0)
    return got


def _mount_web(app: FastAPI, root: Path) -> None:
    """画面の静的なファイルを `/` 以下で配る。ファイルが無い道は index.html（画面の中の道）。/api は含めない。
    パスは resolve() して root の中か確かめる（`..` で外へ出さない）。"""
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str, request: Request):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="見つかりません")
        target = (root / path).resolve() if path else index
        if target != root and root not in target.parents:
            raise HTTPException(status_code=404, detail="見つかりません")
        if path.startswith("assets/"):      # build のファイル名はハッシュつき: 長く覚えさせてよい
            if not target.is_file():
                raise HTTPException(status_code=404, detail="見つかりません")
            gz = _gz_asset(target) if "gzip" in request.headers.get("accept-encoding", "").lower() else None
            if gz is not None:      # 作り置き（最初の 1 回だけ圧縮してメモリに持つ）。JS・CSS は 1/3〜1/4 になる
                return Response(gz, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream", headers={**_HEADERS, "Cache-Control": "public, max-age=31536000, immutable", "Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
            return FileResponse(target, headers={**_HEADERS, "Cache-Control": "public, max-age=31536000, immutable"})
        if target.is_file():
            return FileResponse(target, headers={**_HEADERS, "Cache-Control": "no-cache"})
        return FileResponse(index, headers={**_HEADERS, "Cache-Control": "no-cache"})


def create_app() -> FastAPI:
    app = FastAPI(title="Noesis", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(replication_switch.WriteFence)      # 切り替え中・突き合わせで負けた側の書き込みを断る（読むだけ）
    app.add_middleware(replication_ops.ReplicaOutbox)      # 写しの書き込み操作を送り箱へ（写しでなければ素通し）
    app.add_middleware(autoupdate.ActivityMiddleware)      # 画面の操作の印（自動更新が暇かどうかを見る）
    api = APIRouter(prefix="/api/v1")

    @api.get("/health")
    async def health():
        """生きているか（認証なし。中身は出さない）。"""
        return {"status": "ok", "version": __version__, "platform": config.platform()}

    api.include_router(auth_router.router)
    api.include_router(router.router)
    api.include_router(entities_router.router)
    api.include_router(events_router.router)
    api.include_router(station_router.router)
    api.include_router(kg_router.router)
    api.include_router(kg_router.graph)
    api.include_router(diag_router.router)
    api.include_router(update_router.router)
    api.include_router(analytics_router.router)
    api.include_router(link_router.router)
    api.include_router(board_router.router)
    api.include_router(skills_router.router)
    api.include_router(knowledge_router.router)
    api.include_router(atlas_router.router)
    api.include_router(load_router.router)
    api.include_router(peer_router.router)
    api.include_router(replication_router.router)
    api.include_router(qnap_router.router)
    api.include_router(connectors_router.router)
    api.include_router(connectors_router.documents)
    api.include_router(retrieval_router.router)
    api.include_router(things_router.router)
    api.include_router(watch_router.router)
    api.include_router(watch_router.metrics_router)
    api.include_router(translate_router.router)
    api.include_router(migration_router.router)
    api.include_router(backup_router.router)
    api.include_router(route_map_api.router)
    api.include_router(route_map_api.feature_router)
    app.include_router(api)
    root = web_dir()
    if root is not None:
        _mount_web(app, root)
    return app


app = create_app()
