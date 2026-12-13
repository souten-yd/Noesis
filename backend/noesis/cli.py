"""コマンド: ./hub.sh create-admin（最初の管理者）・./hub.sh run（待ち受けの設定を読んで起動）・./hub.sh set-openrouter-key・./hub.sh llm-try（取り出しを 1 回だけ流す）・./hub.sh measure-migrate（claims.cond を測定へ移す）・./hub.sh measure-extract（1 記事から規則で測定を取り出す）・./hub.sh backup-export／backup-inspect／backup-import／backup-verify（全データの移行）。"""
from __future__ import annotations

import argparse
import getpass
import sys


def _create_admin(args: argparse.Namespace) -> int:
    from noesis import auth

    username = args.username or input("利用者名: ").strip()
    password = getpass.getpass("パスワード（12 文字以上）: ")
    if password != getpass.getpass("もう一度: "):
        print("パスワードが一致しません", file=sys.stderr)
        return 2
    try:
        auth.create_admin(username, password)
    except (ValueError, PermissionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"管理者 {username} を作りました")
    return 0

def _reset_password(args: argparse.Namespace) -> int:
    """利用者のパスワードを付け直す（その場で入力・画面にもログにも出さない）。ログイン中のセッションは消す。API の鍵（つなぎ）は残す。"""
    from noesis import auth

    users = [r[0] for r in auth._db().execute("SELECT username FROM users WHERE active = 1 ORDER BY id")]  # noqa: SLF001
    if not users:
        print("利用者がいません（最初は create-admin）", file=sys.stderr)
        return 1
    name = args.username or input(f"利用者名（{'・'.join(users)}）: ").strip()
    if name not in users:
        print("その利用者はいません", file=sys.stderr)
        return 1
    password = getpass.getpass(f"新しいパスワード（{auth.MIN_PASSWORD} 文字以上）: ")
    if password != getpass.getpass("もう一度: "):
        print("パスワードが一致しません", file=sys.stderr)
        return 2
    try:
        n = auth.reset_password(name, password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"{name} のパスワードを付け直しました（ログイン中のセッション {n} 件を消しました）")
    return 0



def _set_key(args: argparse.Namespace) -> int:
    from noesis import llm

    try:
        llm.set_key(getpass.getpass("OpenRouter の鍵: "))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("鍵を暗号化して保存しました")
    return 0


def _llm_try(args: argparse.Namespace) -> int:
    from noesis import llm_try

    return llm_try.run(args.provider, args.base, args.model, args.items)


def _numeric_try(args: argparse.Namespace) -> int:
    from noesis import numeric_try

    return numeric_try.run(args.provider, args.base, args.model, args.items, bench=args.bench)


def _map_layout(args: argparse.Namespace) -> int:
    from noesis import mapgrav, writer

    info = mapgrav.compute_and_save()
    writer.shutdown()
    print(f"地図の配置を保存しました: {info['nodes']} 点・{info['seconds']} 秒・版 {info['version']}")
    return 0


def _measure_migrate(args: argparse.Namespace) -> int:
    from noesis import db, measure_store

    with db.session() as session:
        result = measure_store.migrate_claims(session, dry_run=args.dry_run, undo=args.undo, limit=args.limit)
        if not args.dry_run:      # 確認だけのときはコミットしない
            session.commit()
    label = "確認（書かない）" if args.dry_run else "戻し" if args.undo else "移行"
    print(f"{label}: 走査 {result['scanned']} 件・追加 {result['added']} 件・除外 {result['skipped']} 件・戻し {result['undone']} 件")
    return 0


def _measure_extract(args: argparse.Namespace) -> int:
    import hashlib

    if args.all:
        _use_data_dir(args)
        from noesis import measure_job, writer

        print(measure_job.run_all(args.limit))
        writer.shutdown()      # meas_v の印（まとめ書きの分）を書き切る
        return 0
    if not args.article:
        print("--article か --all が要ります", file=sys.stderr)
        return 2

    from sqlalchemy import select

    from noesis import db, kg, measure_extract, measure_store, numeric, store
    from noesis.db import ArticleEntity, Entity, NewsItem

    with db.session() as session:
        item = session.scalar(select(NewsItem).where(NewsItem.id == args.article))
        if item is None:
            print("記事が見つかりません", file=sys.stderr)
            return 1
        info = store.item_dict(item)
        body = numeric.full_bodies([args.article]).get(args.article, "")
        text = body or "\n".join([info.get("title") or "", info.get("summary") or ""])
        doc_id = None
        found = kg.docs_of_articles(session, [args.article]).get(args.article)
        if found:
            doc_id = found[0]
        names = list(session.scalars(
            select(Entity.name).join(ArticleEntity, ArticleEntity.entity_id == Entity.id)
            .where(ArticleEntity.article_id == args.article)).all())
        result = measure_extract.analyze(text, known_names=names, doc_id=doc_id)
        drafts = result["measurements"][:args.limit] if args.limit > 0 else result["measurements"]
        budget = result["budget"]
        print(f"記事 {args.article}: 測定 {len(drafts)} 件（全体 {len(result['measurements'])}）"
              f"・曖昧 {len(result['ambiguous'])} 件・衝突 {len(result['conflicts'])} 件"
              f"・予算 {budget['chars']} 文字 / {budget['calls']} 回")
        for draft in drafts:
            conds = ", ".join(f"{c['key']}={c['value_text']}({c['scope']})" for c in draft["conds"])
            print(f"  - {draft['value_text']}{draft['unit_text']} [{draft['metric_id']}] "
                  f"{conds or '条件なし'}")
        for item_ in result["ambiguous"]:
            detail = ", ".join(f"{key}={'/'.join(values)}" for key, values in item_["keys"].items())
            print(f"  - 曖昧: {item_['value_text']} {detail}")
        for entry in result["conflicts"]:
            print(f"  - 衝突: {entry['key']} {entry['value_a']}({entry['scope_a']}) "
                  f"/ {entry['value_b']}({entry['scope_b']})")
        if args.save:
            if doc_id is None:
                kg.sync_documents(session, [args.article])
                found = kg.docs_of_articles(session, [args.article]).get(args.article)
                doc_id = found[0] if found else None
            if doc_id is None:
                print("文書に対応づけられません", file=sys.stderr)
                return 1
            # 一部分（--limit）だけを渡した実行では失効させない（MEASUREMENT 2.7 は取り出し直しのみ）。
            saved = measure_store.save_drafts(
                session, doc_id=doc_id,
                doc_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                drafts=drafts,
                conflicts=[c for c in result["conflicts"]
                           if c.get("measurement_index", -1) < len(drafts)],
                supersede=bool(drafts) and len(drafts) == len(result["measurements"]))
            session.commit()
            print(f"保存: 追加 {saved['added']} 件・重複 {saved['skipped']} 件"
                  f"・置き換え {saved['superseded']} 件・衝突 {saved['conflicts']} 件")
    return 0


def _post_extract(args: argparse.Namespace) -> int:
    """物と関係の後処理を既存の全記事に当てる（冪等・カーソルつきで、止めても続きから。ハブが動いていると書き手が競合するので、止めてから使う）。"""
    _use_data_dir(args)
    from noesis import db as news_db, rel_quality, thing_filter, thing_name, writer

    if _hub_running() and not args.force:
        print("ハブが動いています。止めてから実行するか、--force を付けてください（夜の仕事が同じ処理を少しずつ進めます）", file=sys.stderr)
        return 2
    total: dict[str, int] = {}

    def step(name: str, fn, *, until_empty: str = "") -> None:
        while True:
            def do():
                with news_db.session() as db:
                    r = fn(db)
                    if not args.dry_run:
                        db.commit()
                    else:
                        db.rollback()
                    return r
            r = writer.run(f"news.post_extract.{name}", do, user=False)
            for k, v in r.items():
                if isinstance(v, int) and not isinstance(v, bool):
                    total[f"{name}.{k}"] = total.get(f"{name}.{k}", 0) + v
            if r.get("done") or (until_empty and not r.get(until_empty)) or args.dry_run:
                break

    step("retire", lambda db: thing_filter.retire_sweep(db, limit=args.batch), until_empty="retired")
    step("names", lambda db: thing_name.sweep(db, limit=args.batch))
    step("relations", lambda db: rel_quality.sweep(db, limit=args.batch))
    writer.shutdown()
    print(("（試し: 1 回分だけ・書いていません）" if args.dry_run else "") + " ".join(f"{k}={v}" for k, v in sorted(total.items())))
    return 0


def _use_data_dir(args: argparse.Namespace) -> None:
    import os

    if getattr(args, "data_dir", None):
        os.environ["NOESIS_DATA"] = args.data_dir


def _hub_running() -> bool:
    """この機械のハブが待ち受けているか（health が返るか）。"""
    from noesis import config, egress

    host, port = config.listen()
    host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        return egress.local_status(f"http://{host}:{port}/api/v1/health") == 200      # この機械（ループバック）のハブだけ。出口は egress の関所
    except Exception:  # noqa: BLE001
        return False


def _print_inspect(info: dict) -> None:
    print(f"形式 {info['format']}・アプリ {info['app_version']}・作成 {info['created_at']}・鍵{'を含む' if info['includes_secrets'] else 'は含まない'}・{info['files']} ファイル・{info['bytes']:,} バイト")
    print("  " + " / ".join(f"{h['label']} {h['count']:,}" for h in info["highlights"]) + ("・設定あり" if info["has_settings"] else "・設定なし"))
    for item in info["excluded"]:
        print(f"  含まない: {item}")


def _backup_export(args: argparse.Namespace) -> int:
    from noesis import migration

    _use_data_dir(args)
    try:
        manifest = migration.export_archive(args.out, include_secrets=not args.no_secrets, flush=False, workdir=args.work_dir)
    except migration.MigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"書き出しました: {args.out}（{len(manifest['files'])} ファイル・鍵{'を含む' if manifest['includes_secrets'] else 'は含まない'}）")
    print("注意: 動いているハブのメモリにだけある記事（最大でまとめ書きの間隔）は入りません。確実に写すなら画面の「書き出し」を使うか、ハブを止めてから実行してください")
    return 0


def _backup_inspect(args: argparse.Namespace) -> int:
    from noesis import migration

    _use_data_dir(args)
    try:
        _print_inspect(migration.inspect(args.file, workdir=args.work_dir))
    except migration.MigrationError as exc:
        print(f"断ります: {exc}", file=sys.stderr)
        return 1
    return 0


def _backup_import(args: argparse.Namespace) -> int:
    from noesis import migration

    _use_data_dir(args)
    try:
        info = migration.stage(args.file)
    except migration.MigrationError as exc:
        print(f"断ります: {exc}", file=sys.stderr)
        return 1
    _print_inspect(info)
    if not args.apply_now:
        print("取り込みを予約しました。ハブを再起動すると適用されます（今のデータは restore-backup-<時刻>/ へ退避）")
        return 0
    if _hub_running():
        print("ハブが動いているので今は適用しません。止めてから再度 --apply-now を付けるか、再起動で適用してください", file=sys.stderr)
        return 1
    result = migration.apply_pending()
    if not result or not result["ok"]:
        print(f"適用に失敗しました（元へ戻しました）: {(result or {}).get('error', '')}", file=sys.stderr)
        return 1
    print(f"適用しました。前のデータは {result['backup']}/ に退避しています")
    return 0


def _backup_verify(args: argparse.Namespace) -> int:
    from noesis import migration

    try:
        report = migration.verify(args.file, args.data_dir)
    except migration.MigrationError as exc:
        print(f"照合できません: {exc}", file=sys.stderr)
        return 1
    print(migration.format_verify(report))
    return 0 if report["ok"] else 1


def _gen(args: argparse.Namespace) -> int:
    """世代のバックアップ（backup.py）。list・config・run・test・restore。動いているハブのメモリの未保存分は入らない（画面の「いま作る」を使うか、止めてから）。"""
    from noesis import backup, migration

    _use_data_dir(args)
    try:
        if args.action == "list":
            cfg = backup.load()
            if not cfg["dir"]:
                print("置き場が未設定です（backup-gen config --dir <別のディスクのフォルダ>）")
                return 1
            for g in backup.generations(backup.resolve_dir(cfg["dir"]) / backup.FOLDER):
                print(f"{g['name']}  {g['at']:%Y-%m-%d %H:%M:%S}  {g['size']:,} バイト  {'戻す前' if g['kind'] == 'pre' else ''}")
        elif args.action == "config":
            patch = {k: v for k, v in (("dir", args.dir), ("time", args.time), ("daily_keep", args.daily_keep), ("weekly_keep", args.weekly_keep)) if v is not None}
            cfg = backup.save(patch)
            print({k: v for k, v in cfg.items() if k != "source_id"})
        elif args.action == "run":
            out = backup.run(user=True, flush=False)
            print(out)
            return 0 if out.get("ok") else 1
        elif args.action == "test":
            out = backup.restore_test()
            print(out)
            return 0 if out.get("ok") else 1
        else:
            if not args.name:
                print("--name（世代の名前）が要ります", file=sys.stderr)
                return 1
            info = backup.restore(args.name, flush=False)
            print(f"予約しました（戻す前の今の状態: {info['pre']}）")
            _print_inspect(info["inspect"])
            if args.apply_now:
                if _hub_running():
                    print("ハブが動いているので今は適用しません。止めてから再度、または再起動で適用してください", file=sys.stderr)
                    return 1
                result = migration.apply_pending()
                if not result or not result["ok"]:
                    print(f"適用に失敗しました（元へ戻しました）: {(result or {}).get('error', '')}", file=sys.stderr)
                    return 1
                print(f"適用しました。前のデータは {result['backup']}/ にも退避しています")
    except (backup.BackupError, migration.MigrationError) as exc:
        print(f"断ります: {exc}", file=sys.stderr)
        return 1
    return 0


def _run(args: argparse.Namespace) -> int:
    import uvicorn

    from noesis import config

    from noesis import settings

    host, port = config.listen()
    access = bool(settings.load()["storage"]["access_log"])      # アクセスのログは既定で切（書き込みを増やさない）
    print(f"待ち受け: http://{host}:{port}")
    config_ = uvicorn.Config("noesis.main:app", host=host, port=port, log_level="warning", access_log=access,
                             timeout_graceful_shutdown=GRACEFUL_SECONDS)      # つなぎっぱなしの接続に止められない
    _make_stop_watch_server()(config_).run()
    return 0


GRACEFUL_SECONDS = 5      # 接続を閉じるのを待つ時間（systemd の TimeoutStopSec=120 より十分短く・止まるまで最長 DEADLINE_SECONDS）
DEADLINE_SECONDS = 20      # 停止の合図から、何があっても落とすまでの時間


def _dump_threads() -> str:
    import sys
    import threading
    import traceback

    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():  # noqa: SLF001
        out.append(f"--- {names.get(ident, ident)}\n" + "".join(traceback.format_stack(frame)[-6:]))
    return "\n".join(out)


def _arm_deadline(seconds: float = DEADLINE_SECONDS) -> None:
    """停止の合図から seconds 秒で止まっていなければ、止まらない理由（全スレッドの今の位置）を記録に出して終わる。
    SQLite の書き込みの途中でも、未確定の分は WAL が戻す。120 秒待たされて SIGKILL されるより、理由が残る。"""
    import os
    import threading
    import time

    def run() -> None:
        time.sleep(seconds)
        from noesis import logbuf

        logbuf.stop_note(f"停止の合図から {seconds:g} 秒で止まりませんでした。強制的に終わります。各スレッドの位置:\n{_dump_threads()}")
        os._exit(1)

    threading.Thread(target=run, name="noesis-stop-deadline", daemon=True).start()


def _make_stop_watch_server():
    import uvicorn

    class StopWatchServer(uvicorn.Server):
        _armed = False

        def handle_exit(self, sig, frame):  # noqa: ANN001
            if not self._armed:
                self._armed = True
                _arm_deadline()
            super().handle_exit(sig, frame)

    return StopWatchServer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hub.sh")
    sub = parser.add_subparsers(dest="cmd", required=True)
    admin = sub.add_parser("create-admin", help="最初の管理者を作る")
    admin.add_argument("--username", default="")
    admin.set_defaults(func=_create_admin)
    rp = sub.add_parser("reset-password", help="利用者のパスワードを付け直す（忘れたとき。ログイン中のセッションは消す）")
    rp.add_argument("--username", default="")
    rp.set_defaults(func=_reset_password)
    sub.add_parser("set-openrouter-key", help="OpenRouter の鍵を暗号化して保存する").set_defaults(func=_set_key)
    try_p = sub.add_parser("llm-try", help="取り出しを 1 回だけ流す（本物の LLM の評価用。鍵は環境変数 NOESIS_LLM_TRY_KEY）")
    try_p.add_argument("--provider", choices=("gateway", "openrouter"), default="gateway")
    try_p.add_argument("--base", default="", help="ゲートウェイの基準の URL")
    try_p.add_argument("--model", required=True)
    try_p.add_argument("--items", type=int, default=10)
    try_p.set_defaults(func=_llm_try)
    nt = sub.add_parser("numeric-try", help="数値パスを流して歩留まりを見る（何も書かない。鍵は環境変数 NOESIS_LLM_TRY_KEY か置き場の secretbox）")
    nt.add_argument("--provider", choices=("gateway", "openrouter"), default="gateway")
    nt.add_argument("--base", default="", help="ゲートウェイの基準の URL（省略すると設定の値）")
    nt.add_argument("--model", required=True)
    nt.add_argument("--items", type=int, default=30, help="読む記事の件数（新しい順。候補の文のある記事だけを送る）")
    nt.add_argument("--bench", action="store_true", help="本文にベンチマーク（tok/s など）が載る記事だけを選ぶ（条件の結び付けの確認用）")
    nt.set_defaults(func=_numeric_try)
    pe = sub.add_parser("post-extract", help="物と関係の後処理（名前の整え・複合名の分割・除外・確かさの付け直し・述語の選び直し）を既存の全記事に当てる（冪等・再開できる）")
    pe.add_argument("--batch", type=int, default=500)
    pe.add_argument("--dry-run", action="store_true", help="1 回分だけ流して書かない")
    pe.add_argument("--force", action="store_true", help="ハブが動いていても流す")
    pe.add_argument("--data-dir", default="")
    pe.set_defaults(func=_post_extract)
    sub.add_parser("map-layout", help="知識の地図の配置（ForceAtlas2）と重要度を今すぐ計算して保存する（夜の仕事と同じ）").set_defaults(func=_map_layout)
    mm = sub.add_parser("measure-migrate", help="既存の claims.cond を測定の表へ移す（冪等。dry-run と undo ができる）")
    mm.add_argument("--undo", action="store_true", help="legacy:claims の測定だけを消す（claims は触らない）")
    mm.add_argument("--dry-run", action="store_true", help="数えるだけで書かない")
    mm.add_argument("--limit", type=int, default=None, help="処理する主張の件数（省略すると全件）")
    mm.set_defaults(func=_measure_migrate)
    me = sub.add_parser("measure-extract", help="1 記事から規則で測定を取り出す（LLM なし。既定は表示だけ）")
    me.add_argument("--article", type=int, default=0, help="記事の id（--all のときは不要）")
    me.add_argument("--all", action="store_true", help="取り出しが済んだ全記事（古い記事も）を測定の表へ保存する（印があるので止めても続きから。--limit は記事の数。ハブを止めてから）")
    me.add_argument("--data-dir", default="")
    me.add_argument("--save", action="store_true", help="指定したときだけ測定の表へ保存する（既定は表示だけ）")
    me.add_argument("--limit", type=int, default=0,
                    help="表示・保存する測定の上限（0 は記事の全件。既定 0）")
    me.set_defaults(func=_measure_extract)
    be = sub.add_parser("backup-export", help="全データを 1 つのファイル（tar.gz）へ書き出す（読むだけ。NOESIS_DATA か --data-dir の置き場）")
    be.add_argument("--out", required=True)
    be.add_argument("--no-secrets", action="store_true", help="暗号化の鍵・秘密・API トークンを含めない")
    be.add_argument("--data-dir")
    be.add_argument("--work-dir", help="作業の一時の置き場（既定は置き場の restore-work/。本物の置き場に何も作りたくないときに指定）")
    be.set_defaults(func=_backup_export)
    bi = sub.add_parser("backup-inspect", help="書き出したファイルの中身を検査する（何も書かない）")
    bi.add_argument("file")
    bi.add_argument("--data-dir")
    bi.add_argument("--work-dir")
    bi.set_defaults(func=_backup_inspect)
    bm = sub.add_parser("backup-import", help="書き出したファイルの取り込みを予約する（次の起動で適用。止まっていれば --apply-now で今すぐ）")
    bm.add_argument("file")
    bm.add_argument("--apply-now", action="store_true")
    bm.add_argument("--data-dir")
    bm.set_defaults(func=_backup_import)
    bv = sub.add_parser("backup-verify", help="書き出したファイルと、取り込んだ先の置き場を、全表の行数・中身のハッシュ・ファイルの sha256 で比べる")
    bv.add_argument("file")
    bv.add_argument("--data-dir", required=True)
    bv.set_defaults(func=_backup_verify)
    bg = sub.add_parser("backup-gen", help="世代のバックアップ: list・config・run・test（戻す試験）・restore（--name。今の状態を 1 世代残して予約）")
    bg.add_argument("action", choices=["list", "config", "run", "test", "restore"])
    bg.add_argument("--name")
    bg.add_argument("--dir")
    bg.add_argument("--time")
    bg.add_argument("--daily-keep", type=int)
    bg.add_argument("--weekly-keep", type=int)
    bg.add_argument("--apply-now", action="store_true")
    bg.add_argument("--data-dir")
    bg.set_defaults(func=_gen)
    sub.add_parser("run", help="起動する").set_defaults(func=_run)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
