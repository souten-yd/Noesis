"""設定の文書（sources・connectors・channels・prefs・settings の共有部分）を「項目ごと」に合わせる（設計は docs/REPLICATION.md 4.5 章）。

- **mine** は id を残す側（正本・突き合わせで勝った側）、**theirs** は相手（写しが足した分・負けた側の分）、**base** は両方が分かれる前の文書（分かる時だけ）。
  base があれば 3 者の合わせ（theirs だけが変えた項目は theirs・mine だけが変えた項目は mine・両方なら mine）。base が無ければ和集合（mine が優先。相手の削除は知り得ないので反映しない）。
- 取得先の「id」: sources.json の項目は自然な鍵（rss・pages は URL、github・codeberg・reddit・discourse は名前）そのもの、connectors.json は固定の connector id なので、
  同じ id で別の取得先は成り立たない（項目ごとの合わせだけ）。**ぶつかりうるのは channels（検索テーマ）の id** で、ここだけ振り直す（下の `merge_channels`）。
  同じ id で中身（`channel_identity`: 名前・含める語・種類の絞り込み）が違えば mine の id を残して theirs を新しい id へ、
  中身が同じで id だけ違えば 1 つにまとめて mine の id へ寄せる。振り直しの表（remap）は、記事の source_key（`search:<id>:…`）・取得の状態・sources.json の
  取得先ごとの表（intervals・disabled・fixed・origins・categories）の付け替えに使う（`remap_key`）。
- 純粋な関数だけ（読み書きは呼ぶ側）。同じ入力には同じ答え（冪等: 合わせた結果をもう一度 theirs と合わせても変わらない）。
"""
from __future__ import annotations

import copy
import json
import re

MISSING = object()
MAX_CHANNELS = 12
_ID_BASE = 26
_SOURCE_KEY_TABLES = ("intervals", "origins", "categories")      # {source_key: 値}
_SOURCE_KEY_LISTS = ("disabled", "fixed")                          # [source_key]
_LIST_KEYS = {"rss": "url", "pages": "url"}                         # 辞書の一覧: 項目の鍵


# ---- 一般の 3 者の合わせ ----

def merge_value(base, mine, theirs, *, path: tuple = (), keys: dict | None = None, notes: list | None = None):
    """JSON の値を項目ごとに合わせる。base が MISSING なら和集合の扱い。両方が同じ項目を別の値に変えたら mine を採り、notes に path を足す。"""
    keys = _LIST_KEYS if keys is None else keys
    if mine == theirs:
        return copy.deepcopy(mine)
    has_base = base is not MISSING
    if has_base and theirs == base:
        return copy.deepcopy(mine)
    if has_base and mine == base:
        return copy.deepcopy(theirs)
    if isinstance(mine, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        out: dict = {}
        for k in list(mine) + [k for k in theirs if k not in mine]:
            if k in mine and k in theirs:
                out[k] = merge_value(b.get(k, MISSING) if has_base and isinstance(base, dict) else MISSING, mine[k], theirs[k], path=path + (k,), keys=keys, notes=notes)
            elif k in mine:      # mine にだけある: theirs が消したのでなければ残す（base が無ければ消したかは分からない）
                if has_base and k in b and mine[k] == b[k]:
                    continue      # theirs が削除・mine は触っていない
                out[k] = copy.deepcopy(mine[k])
            else:      # theirs にだけある
                if has_base and k in b:
                    continue      # mine が削除した（theirs が触っていても mine の削除を採る）
                out[k] = copy.deepcopy(theirs[k])
        return out
    if isinstance(mine, list) and isinstance(theirs, list):
        b = base if isinstance(base, list) else None
        key = keys.get(path[-1]) if path else None
        if key and all(isinstance(x, dict) for x in mine + theirs):
            return _merge_keyed(b, mine, theirs, key, path, keys, notes)
        if all(not isinstance(x, (dict, list)) for x in mine + theirs):
            drop = {x for x in (b or []) if x not in theirs}       # theirs が消した
            gone = {x for x in (b or []) if x not in mine}         # mine が消した
            out = [x for x in mine if not (x in drop and b is not None)]
            out += [x for x in theirs if x not in mine and x not in gone]
            return list(dict.fromkeys(out))
    if notes is not None and (not has_base or (mine != base and theirs != base)):
        notes.append("/".join(map(str, path)))
    return copy.deepcopy(mine)      # 食い違い: mine（正本・勝った側）


def _merge_keyed(base: list | None, mine: list, theirs: list, key: str, path: tuple, keys: dict, notes: list | None) -> list:
    bmap = {x.get(key): x for x in (base or [])}
    tmap = {x.get(key): x for x in theirs}
    out = []
    for m in mine:
        k = m.get(key)
        if k in tmap:
            out.append(merge_value(bmap.get(k, MISSING) if base is not None else MISSING, m, tmap[k], path=path + (k,), keys=keys, notes=notes))
        elif base is not None and k in bmap and m == bmap[k]:
            continue      # theirs が消した
        else:
            out.append(copy.deepcopy(m))
    mine_keys = {m.get(key) for m in mine}
    for t in theirs:
        k = t.get(key)
        if k in mine_keys or (base is not None and k in bmap):      # mine にある（上で合わせた）・mine が消した
            continue
        out.append(copy.deepcopy(t))
    return out


# ---- チャンネル（id が振り直しの対象） ----

def channel_identity(ch: dict) -> tuple:
    """検索テーマの「同じもの」の判定: 名前・含める語・種類の絞り込み（色・件数・言語・外す語は同じものの設定の違い）。"""
    return (re.sub(r"\s+", " ", str(ch.get("name") or "")).strip().lower(),
            tuple(sorted(str(w).strip().lower() for w in ch.get("include") or [])), tuple(sorted(ch.get("kinds") or [])))


def free_id(want: str, taken: set[str]) -> str:
    base, n, cid = want, 2, want
    while cid in taken:
        cid, n = f"{base[:_ID_BASE]}-{n}", n + 1
    return cid


def merge_channels(mine: list[dict], theirs: list[dict], base: list[dict] | None = None, notes: list | None = None) -> tuple[list[dict], dict[str, str], list[str]]:
    """チャンネルの一覧を合わせる。戻りは (合わせた一覧, 振り直しの表 {theirs の id: 新しい id}, 足せなかった id)。"""
    bmap = {c["id"]: c for c in base} if base is not None else None
    result = [copy.deepcopy(c) for c in mine]
    by_id = {c["id"]: i for i, c in enumerate(result)}
    t_ids = {t["id"] for t in theirs}
    taken = set(by_id) | t_ids
    remap: dict[str, str] = {}
    lost: list[str] = []
    if bmap is not None:      # theirs が消した項目（mine が触っていなければ消す）
        gone = {k for k, b in bmap.items() if k not in t_ids and k in by_id and result[by_id[k]] == b}
        result = [c for c in result if c["id"] not in gone]
        by_id = {c["id"]: i for i, c in enumerate(result)}
    for t in theirs:
        tid = t["id"]
        if bmap is not None and tid in bmap:      # もとからある項目: 編集の合わせ（id の取り違えではない）
            if tid in by_id:
                result[by_id[tid]] = merge_value(bmap[tid], result[by_id[tid]], t, path=("channels", tid), notes=notes)
            continue
        same_id = result[by_id[tid]] if tid in by_id else None
        if same_id is not None and channel_identity(same_id) == channel_identity(t):
            result[by_id[tid]] = merge_value(MISSING, same_id, t, path=("channels", tid), notes=notes)      # 同じ id・同じ中身
            continue
        twin = next((c for c in result if channel_identity(c) == channel_identity(t)), None)
        if twin is not None:      # 中身が同じで id だけ違う: 1 つにまとめて mine の id へ
            remap[tid] = twin["id"]
            continue
        new = dict(copy.deepcopy(t))
        if same_id is not None:      # 同じ id で別物: mine の id を残して theirs を振り直す
            new["id"] = free_id(tid, taken | {c["id"] for c in result})
            remap[tid] = new["id"]
        if len(result) >= MAX_CHANNELS:
            lost.append(tid)
            remap.pop(tid, None)
            continue
        result.append(new)
        by_id[new["id"]] = len(result) - 1
        taken.add(new["id"])
    return result, remap, lost


def channel_remap(mine: list[dict], theirs: list[dict]) -> dict[str, str]:
    """合わせたあとの mine と theirs から、theirs の id が mine のどの id になったか（記事の付け替え用。何度呼んでも同じ）。"""
    out: dict[str, str] = {}
    mids = {c["id"] for c in mine}
    for t in theirs:
        if t["id"] in mids and channel_identity(next(c for c in mine if c["id"] == t["id"])) == channel_identity(t):
            continue
        twin = next((c for c in mine if channel_identity(c) == channel_identity(t)), None)
        if twin is not None and twin["id"] != t["id"]:
            out[t["id"]] = twin["id"]
    return out


_SEARCH = re.compile(r"^search:([^:]+):")


def remap_key(key: str, remap: dict[str, str]) -> str:
    """source_key の `search:<channel id>:…` を振り直しの表で付け替える（それ以外はそのまま）。"""
    m = _SEARCH.match(key or "")
    if m and m.group(1) in remap:
        return f"search:{remap[m.group(1)]}:" + key[m.end():]
    return key


def remap_sources(doc: dict, remap: dict[str, str]) -> dict:
    """sources.json の取得先ごとの表（intervals・origins・categories・disabled・fixed）の source_key を付け替える。"""
    if not remap:
        return doc
    out = dict(doc)
    for k in _SOURCE_KEY_TABLES:
        if isinstance(out.get(k), dict):
            out[k] = {remap_key(a, remap): b for a, b in out[k].items()}
    for k in _SOURCE_KEY_LISTS:
        if isinstance(out.get(k), list):
            out[k] = list(dict.fromkeys(remap_key(a, remap) for a in out[k]))
    return out


# ---- 文書ごと ----

def merge_channels_doc(mine: dict, theirs: dict, base: dict | None = None) -> tuple[dict, dict[str, str], dict]:
    notes: list[str] = []
    chans, remap, lost = merge_channels(mine.get("channels", []), theirs.get("channels", []), None if base is None else base.get("channels", []), notes)
    rest_m = {k: v for k, v in mine.items() if k != "channels"}
    rest_t = {k: v for k, v in theirs.items() if k != "channels"}
    rest_b = MISSING if base is None else {k: v for k, v in base.items() if k != "channels"}
    out = merge_value(rest_b, rest_m, rest_t, notes=notes)
    out = {"channels": chans, **out}
    return out, remap, {"conflicts": notes, "unresolved": lost}


def merge_doc(name: str, mine: dict, theirs: dict, base: dict | None = None, remap: dict[str, str] | None = None) -> tuple[dict, dict[str, str], dict]:
    """文書 1 つを合わせる。sources は theirs の source_key を remap で付け替えてから。戻りは (合わせた文書, 振り直しの表, {conflicts, unresolved})。"""
    if name == "channels":
        return merge_channels_doc(mine, theirs, base)
    notes: list[str] = []
    if name == "sources":
        theirs = remap_sources(theirs, remap or {})
        base = remap_sources(base, remap or {}) if base is not None else None
    out = merge_value(MISSING if base is None else base, mine, theirs, notes=notes)
    return out, {}, {"conflicts": notes, "unresolved": []}


def dumps(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=1)
