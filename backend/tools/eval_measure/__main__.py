"""`./hub.sh eval-measure <sub>`: 抽出の独立した物差し（MEASUREMENT 5.1・5.2）。出力先は評価の置き場（リポジトリの外）。

  sample        --out sample.jsonl [--data <置き場>] [--n 120] [--ratio bench=3,price=1,spec=1] [--seed 1]
  draft         --sample sample.jsonl --out draft.jsonl [--limit N]    （環境変数 EVAL_MEASURE_LLM_URL・_MODEL・_KEY）
  verify-sheet  --sample sample.jsonl --draft draft.jsonl --out <ディレクトリ>   （sheet.md と gold.todo.jsonl）
  check-gold    --sample sample.jsonl --gold gold.jsonl
  score         --sample sample.jsonl --gold gold.jsonl --out result   （result.json と result.md）
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _db_path(data: str) -> Path:
    base = Path(data).expanduser() if data else (
        Path(os.environ["NEWSHUB_DATA"]).expanduser() if os.environ.get("NEWSHUB_DATA") else Path.home() / ".local" / "share" / "qnapnewshub")
    return base.resolve() / "news" / "news.sqlite3"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval-measure", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--out", required=True)
    s.add_argument("--data", default="", help="置き場（既定は NEWSHUB_DATA）。DB は読み取り専用で開く")
    s.add_argument("--n", type=int, default=120)
    s.add_argument("--ratio", default="bench=3,price=1,spec=1")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--min-chars", type=int, default=300)
    s.add_argument("--max-chars", type=int, default=30000)
    d = sub.add_parser("draft")
    d.add_argument("--sample", required=True)
    d.add_argument("--out", required=True)
    d.add_argument("--limit", type=int, default=0)
    v = sub.add_parser("verify-sheet")
    v.add_argument("--sample", required=True)
    v.add_argument("--draft", required=True)
    v.add_argument("--out", required=True)
    c = sub.add_parser("check-gold")
    c.add_argument("--sample", required=True)
    c.add_argument("--gold", required=True)
    sc = sub.add_parser("score")
    sc.add_argument("--sample", required=True)
    sc.add_argument("--gold", required=True)
    sc.add_argument("--out", required=True, help="出力の接頭辞（.json と .md を書く）")
    a = ap.parse_args(argv)

    if a.cmd == "sample":
        from . import sample

        info = sample.run(_db_path(a.data), Path(a.out).expanduser(), a.n, sample.parse_ratio(a.ratio), a.seed, a.min_chars, a.max_chars)
        print("記事を選びました:", info)
        return 0
    if a.cmd == "draft":
        from . import draft

        try:
            cfg = draft.env_config()
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        print("下書き:", draft.run(a.sample, a.out, draft.make_chat(cfg), a.limit))
        return 0
    if a.cmd == "verify-sheet":
        from . import sheet

        print("検証表を作りました:", sheet.build(a.sample, a.draft, a.out))
        return 0
    if a.cmd == "check-gold":
        from . import sheet

        problems = sheet.check(a.sample, a.gold)
        for p in problems[:200]:
            print("NG", p)
        print("合格" if not problems else f"不合格（{len(problems)} 件）")
        return 0 if not problems else 1
    from . import score

    out = Path(a.out).expanduser()
    r = score.run(a.sample, a.gold, Path(str(out) + ".json"), Path(str(out) + ".md"))
    print(score.table(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
