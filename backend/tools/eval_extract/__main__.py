"""`./hub.sh eval-extract --data <DB の置き場か news.sqlite3> --gold <正解の置き場> --out <md> [--json <json>] [--check-gold]`

物（entities）・関係（relations）・主張（claims）の抽出の質を、正解データ（リポジトリの外。注釈の規則は置き場の README.md）で測る。
DB は読み取り専用（mode=ro）で開く。常駐の本番の DB を指してもよい（書かない・止めない）。外へ通信しない・LLM は呼ばない。
結果は評価の置き場へ。リポジトリに入れない（docs/MEASUREMENT.md §5.3）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def jsonable(o):
    """JSON に書ける形へ（タプルの鍵は "a→b"・集合とタプルは配列）。"""
    if isinstance(o, dict):
        return {("→".join(map(str, k)) if isinstance(k, tuple) else str(k)): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in o]
    return o


def run(db: Path, gold_dir: Path, check_only: bool = False, split: str = "all", min_conf: float = 0.0) -> dict:
    from . import dbread, gold, score

    docs = gold.split(gold.load(gold_dir), split)
    conn = dbread.open_ro(db)
    try:
        media = dbread.media_keys(conn)
        arts: list[dict] = []
        sha_bad: list[int] = []
        no_extract = 0
        for doc in docs:
            if doc["status"] != "ok":
                continue
            head = dbread.article_head(conn, doc["article_id"])
            if head is None:
                raise gold.GoldError(f"記事 {doc['article_id']} が DB にありません")
            if head["body_sha256"] != doc["body_sha256"]:
                sha_bad.append(doc["article_id"])
            if check_only:
                continue
            data = {"entities": dbread.entities_of(conn, head["id"]), "relations": [r for r in dbread.relations_of(conn, head["id"]) if r["conf"] >= min_conf],
                    "claims": dbread.claims_of(conn, head["id"])}
            if not data["entities"]:
                no_extract += 1
            arts.append(score.score_article(doc, head, data, media))
    finally:
        conn.close()
    n_ok = sum(1 for d in docs if d["status"] == "ok")
    result = {"meta": {"db": str(db), "gold": str(gold_dir), "n_ok": n_ok, "n_hold": len(docs) - n_ok, "no_extract": no_extract,
                       "sha_mismatch": len(sha_bad), "sha_mismatch_ids": sha_bad, "split": split, "min_conf": min_conf}, "articles": arts}
    if not check_only:
        result["all"] = score.summarize(arts)
        result["by_lang"] = {lang: score.summarize([a for a in arts if a["lang"] == lang]) for lang in sorted({a["lang"] for a in arts}) if lang}
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval-extract", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="", help="置き場（既定は NEWSHUB_DATA か本番の置き場）か news.sqlite3 そのもの。読み取り専用で開く")
    ap.add_argument("--gold", required=True, help="正解の置き場（記事ごとの JSON）")
    ap.add_argument("--out", default="", help="結果の Markdown")
    ap.add_argument("--json", default="", help="結果の JSON（任意）")
    ap.add_argument("--split", default="all", choices=("all", "dev", "confirm"), help="正解の分け方。dev＝id 昇順の偶数番目（規則を作るときだけ見る）・confirm＝奇数番目（最後に 1 回だけ測る）・all＝全部")
    ap.add_argument("--min-conf", type=float, default=0.0, help="確かさがこの値以上の関係だけを数える（既定 0＝全部。文脈に出す閾値で測るとき）")
    ap.add_argument("--replies", nargs="+", default=[], help="保存した LLM の返事（raw-*.json・full-*.json）。DB の抽出の代わりに返事を本番と同じ検査・後処理に通して採点する（LLM は呼ばない）。--out は省略すると標準出力")
    ap.add_argument("--check-gold", action="store_true", help="正解の形・本文の hash だけ検査して終わる")
    a = ap.parse_args(argv)
    from . import dbread, gold

    if a.replies:
        from . import replies

        try:
            return replies.main(a.replies, dbread.db_path(a.data), Path(a.gold), Path(a.out).expanduser() if a.out else None, Path(a.json).expanduser() if a.json else None)
        except (gold.GoldError, FileNotFoundError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        db = dbread.db_path(a.data)
        result = run(db, Path(a.gold), a.check_gold, a.split, a.min_conf)
    except (gold.GoldError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    meta = result["meta"]
    if a.check_gold:
        print(f"正解 {meta['n_ok']} 記事（保留 {meta['n_hold']}）。本文の hash が違う記事: {meta['sha_mismatch']} {meta['sha_mismatch_ids']}")
        return 1 if meta["sha_mismatch"] else 0
    if not a.out:
        print("--out が要ります", file=sys.stderr)
        return 2
    from . import report

    out = Path(a.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.render(result), encoding="utf-8")
    if a.json:
        Path(a.json).expanduser().write_text(json.dumps(jsonable(result), ensure_ascii=False, indent=1), encoding="utf-8")
    e, r = result["all"]["entity"], result["all"]["relation"]
    print(f"物 P {e['p']:.3f} R {e['r']:.3f} F1 {e['f1']:.3f} / 関係 P {r['p']:.3f} R {r['r']:.3f}（{meta['n_ok']} 記事）→ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
