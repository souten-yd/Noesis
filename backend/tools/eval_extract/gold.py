"""正解データ（gold）の読み込みと形の検査。

置き場（リポジトリの外）: 記事 1 件 = 1 つの JSON（`<記事 id>.json`）。形:
  article_id・title・lang・source・body_sha256・status（"ok"｜"hold"）・hold_reason・
  entities: [{name（正式名）, type（extract.ENTITY_TYPES）, aliases[]}]・
  relations: [{subject, predicate（extract.REL_TYPES）, object, quote（原文の根拠）}]（subject・object は entities の name）・
  claims: [{about（entities の name）, kind（extract.FACT_KINDS）, text}]
status が hold の記事は数から外す。注釈の規則は置き場の README.md。
"""
from __future__ import annotations

import json
from pathlib import Path

from qnapnewshub import extract


class GoldError(ValueError):
    pass


def validate(doc: dict, where: str = "") -> list[str]:
    errs: list[str] = []
    tag = where or str(doc.get("article_id", "?"))
    for k in ("article_id", "title", "body_sha256", "status", "entities", "relations", "claims"):
        if k not in doc:
            errs.append(f"{tag}: {k} がありません")
    if errs:
        return errs
    if doc["status"] not in ("ok", "hold"):
        errs.append(f"{tag}: status は ok か hold")
    names: set[str] = set()
    for e in doc["entities"]:
        if not str(e.get("name", "")).strip():
            errs.append(f"{tag}: 名前の無い物")
        if e.get("type") not in extract.ENTITY_TYPES:
            errs.append(f"{tag}: 種類 {e.get('type')!r} は語彙に無い")
        if e["name"] in names:
            errs.append(f"{tag}: 物 {e['name']!r} が重複")
        names.add(e["name"])
    for r in doc["relations"]:
        if r.get("predicate") not in extract.REL_TYPES:
            errs.append(f"{tag}: 述語 {r.get('predicate')!r} は語彙に無い")
        for side in ("subject", "object"):
            if r.get(side) not in names:
                errs.append(f"{tag}: 関係の {side} {r.get(side)!r} が物に無い")
        if not str(r.get("quote", "")).strip():
            errs.append(f"{tag}: 関係に根拠の引用が無い")
    for c in doc["claims"]:
        if c.get("kind") not in extract.FACT_KINDS:
            errs.append(f"{tag}: 主張の種類 {c.get('kind')!r} は語彙に無い")
        if c.get("about") not in names:
            errs.append(f"{tag}: 主張の about {c.get('about')!r} が物に無い")
    return errs


def load(gold_dir: Path | str) -> list[dict]:
    d = Path(gold_dir).expanduser().resolve()
    if not d.is_dir():
        raise GoldError(f"{d} がありません")
    docs: list[dict] = []
    errs: list[str] = []
    for p in sorted(d.glob("*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errs.append(f"{p.name}: JSON として読めません（{exc}）")
            continue
        errs += validate(doc, p.name)
        docs.append(doc)
    if errs:
        raise GoldError("\n".join(errs))
    if not docs:
        raise GoldError(f"{d} に正解の JSON がありません")
    return docs


SPLITS = ("all", "dev", "confirm")


def split(docs: list[dict], which: str) -> list[dict]:
    """過学習を防ぐ分割。status が ok の記事の id を昇順に並べ（0 始まり）、偶数番目を開発用（dev）・奇数番目を確認用（confirm）にする。hold は両方から外す。
    規則は dev だけを見て作り、confirm は最後に 1 回だけ測る。all は分けない（従来どおり）。"""
    if which not in SPLITS:
        raise GoldError(f"--split は {', '.join(SPLITS)} のどれか")
    if which == "all":
        return docs
    ok = sorted((d for d in docs if d["status"] == "ok"), key=lambda d: int(d["article_id"]))
    keep = {d["article_id"] for i, d in enumerate(ok) if (i % 2 == 0) == (which == "dev")}
    return [d for d in docs if d["status"] != "ok" or d["article_id"] in keep]
