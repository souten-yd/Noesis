"""コマンド: ./hub.sh create-admin（最初の管理者）・./hub.sh run（待ち受けの設定を読んで起動）・./hub.sh set-openrouter-key・./hub.sh llm-try（取り出しを 1 回だけ流す）・./hub.sh measure-migrate（claims.cond を測定へ移す）・./hub.sh measure-extract（1 記事から規則で測定を取り出す）。"""
from __future__ import annotations

import argparse
import getpass
import sys


def _create_admin(args: argparse.Namespace) -> int:
    from qnapnewshub import auth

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


def _set_key(args: argparse.Namespace) -> int:
    from qnapnewshub import llm

    try:
        llm.set_key(getpass.getpass("OpenRouter の鍵: "))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("鍵を暗号化して保存しました")
    return 0


def _llm_try(args: argparse.Namespace) -> int:
    from qnapnewshub import llm_try

    return llm_try.run(args.provider, args.base, args.model, args.items)


def _numeric_try(args: argparse.Namespace) -> int:
    from qnapnewshub import numeric_try

    return numeric_try.run(args.provider, args.base, args.model, args.items, bench=args.bench)


def _map_layout(args: argparse.Namespace) -> int:
    from qnapnewshub import mapgrav, writer

    info = mapgrav.compute_and_save()
    writer.shutdown()
    print(f"地図の配置を保存しました: {info['nodes']} 点・{info['seconds']} 秒・版 {info['version']}")
    return 0


def _measure_migrate(args: argparse.Namespace) -> int:
    from qnapnewshub import db, measure_store

    with db.session() as session:
        result = measure_store.migrate_claims(session, dry_run=args.dry_run, undo=args.undo, limit=args.limit)
        if not args.dry_run:      # 確認だけのときはコミットしない
            session.commit()
    label = "確認（書かない）" if args.dry_run else "戻し" if args.undo else "移行"
    print(f"{label}: 走査 {result['scanned']} 件・追加 {result['added']} 件・除外 {result['skipped']} 件・戻し {result['undone']} 件")
    return 0


def _measure_extract(args: argparse.Namespace) -> int:
    import hashlib

    from sqlalchemy import select

    from qnapnewshub import db, kg, measure_extract, measure_store, numeric, store
    from qnapnewshub.db import ArticleEntity, Entity, NewsItem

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


def _run(args: argparse.Namespace) -> int:
    import uvicorn

    from qnapnewshub import config

    from qnapnewshub import settings

    host, port = config.listen()
    access = bool(settings.load()["storage"]["access_log"])      # アクセスのログは既定で切（書き込みを増やさない）
    print(f"待ち受け: http://{host}:{port}")
    uvicorn.run("qnapnewshub.main:app", host=host, port=port, log_level="warning", access_log=access)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hub.sh")
    sub = parser.add_subparsers(dest="cmd", required=True)
    admin = sub.add_parser("create-admin", help="最初の管理者を作る")
    admin.add_argument("--username", default="")
    admin.set_defaults(func=_create_admin)
    sub.add_parser("set-openrouter-key", help="OpenRouter の鍵を暗号化して保存する").set_defaults(func=_set_key)
    try_p = sub.add_parser("llm-try", help="取り出しを 1 回だけ流す（本物の LLM の評価用。鍵は環境変数 NEWSHUB_LLM_TRY_KEY）")
    try_p.add_argument("--provider", choices=("gateway", "openrouter"), default="gateway")
    try_p.add_argument("--base", default="", help="ゲートウェイの基準の URL")
    try_p.add_argument("--model", required=True)
    try_p.add_argument("--items", type=int, default=10)
    try_p.set_defaults(func=_llm_try)
    nt = sub.add_parser("numeric-try", help="数値パスを流して歩留まりを見る（何も書かない。鍵は環境変数 NEWSHUB_LLM_TRY_KEY か置き場の secretbox）")
    nt.add_argument("--provider", choices=("gateway", "openrouter"), default="gateway")
    nt.add_argument("--base", default="", help="ゲートウェイの基準の URL（省略すると設定の値）")
    nt.add_argument("--model", required=True)
    nt.add_argument("--items", type=int, default=30, help="読む記事の件数（新しい順。候補の文のある記事だけを送る）")
    nt.add_argument("--bench", action="store_true", help="本文にベンチマーク（tok/s など）が載る記事だけを選ぶ（条件の結び付けの確認用）")
    nt.set_defaults(func=_numeric_try)
    sub.add_parser("map-layout", help="知識の地図の配置（ForceAtlas2）と重要度を今すぐ計算して保存する（夜の仕事と同じ）").set_defaults(func=_map_layout)
    mm = sub.add_parser("measure-migrate", help="既存の claims.cond を測定の表へ移す（冪等。dry-run と undo ができる）")
    mm.add_argument("--undo", action="store_true", help="legacy:claims の測定だけを消す（claims は触らない）")
    mm.add_argument("--dry-run", action="store_true", help="数えるだけで書かない")
    mm.add_argument("--limit", type=int, default=None, help="処理する主張の件数（省略すると全件）")
    mm.set_defaults(func=_measure_migrate)
    me = sub.add_parser("measure-extract", help="1 記事から規則で測定を取り出す（LLM なし。既定は表示だけ）")
    me.add_argument("--article", type=int, required=True, help="記事の id（必須）")
    me.add_argument("--save", action="store_true", help="指定したときだけ測定の表へ保存する（既定は表示だけ）")
    me.add_argument("--limit", type=int, default=0,
                    help="表示・保存する測定の上限（0 は記事の全件。既定 0）")
    me.set_defaults(func=_measure_extract)
    sub.add_parser("run", help="起動する").set_defaults(func=_run)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
