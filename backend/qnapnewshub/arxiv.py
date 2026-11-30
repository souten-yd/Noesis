"""arXiv の取り込みの部品（通信はしない純粋な関数と、DB を読むだけの整理）。

2026-11-30 利用者「arXiv を知識の土台として取り込む。価値が高く・速く・容量を節約」。3 つの道:
  A. 新着の全件: arXiv の分野の RSS（rss.arxiv.org）は 1 取得先 ARXIV_MAX_PER_SOURCE 件まで（ほかの取得先は 30 件のまま）。
     同じ論文が複数の分野の RSS に載るので、記事も論文の文書も **arXiv ID で 1 件**にまとめる（merge_feed_items）。
     RSS の "Announce Type"（new・cross・replace・replace-cross）: replace は版の更新なので、すでにある記事・論文だけを更新し、新しい記事・文書にはしない。
  B. 取りこぼしの補い: 分野の最後の成功した取得から GAP_HOURS 時間以上空いたら、その分野だけ公式 API（export.arxiv.org）で空いた期間の新着を補う（conn_impl.arxiv_api）。
  C. 言及された論文だけ取る: ニュースの記事に出てくる arXiv ID（find_ids）で、論文の文書がまだ無いものだけ API の id_list で取る（conn_impl.arxiv_api）。
使う道は rss.arxiv.org と export.arxiv.org の API だけ（arxiv.org の HTML は巡らない）。通信は既存の関所（net.get・connectors.Ctx）。全文は扱わない（書誌と要旨は CC0）。
このモジュールは sources を import しない（sources が使う）。ID の正規化は docstore.norm_arxiv の規則。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urlsplit

RSS_HOST = "rss.arxiv.org"
API_URL = "https://export.arxiv.org/api/query"
FEED_KEY_PREFIX = f"rss:https://{RSS_HOST}/"
MAX_PER_FEED = 2000      # arXiv の RSS の 1 取得先の安全の上限（ほかの取得先は sources.MAX_PER_SOURCE）
GAP_HOURS = 30           # 最後の成功した取得からこれ以上空いた分野だけ、API で補う
ABSTRACT_CHARS = 6000    # 要旨の保存の上限（docstore.ABSTRACT_MAX に合わせる）

_ANNOUNCE = re.compile(r"^\s*arXiv:(\S+)\s+Announce Type:\s*(\S+)\s+Abstract:\s*", re.I)
_CAT = re.compile(r"^[a-z][a-z\-]{1,20}(?:\.[A-Za-z\-]{2,12})?$")
# 本文中の arXiv ID: URL（abs・pdf・html）か "arXiv:" の後ろ。新形式 YYMM.NNNNN（月は 01〜12）と旧形式 archive/NNNNNNN
_MENTION = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv\s*:\s*)((?:\d{4}\.\d{4,5})|(?:[a-z\-]+(?:\.[A-Za-z]{2})?/\d{7}))(?:v\d+)?", re.I)


def is_feed_key(source_key: str) -> bool:
    """arXiv の RSS の取得先の source_key（rss:https://rss.arxiv.org/…）か。"""
    return str(source_key).startswith(FEED_KEY_PREFIX)


def categories_of(source_key: str) -> list[str]:
    """RSS の取得先の分野の一覧（rss.arxiv.org/rss/cs.CL+cs.AI → [cs.CL, cs.AI]）。形が違うものは捨てる。"""
    if not is_feed_key(source_key):
        return []
    path = urlsplit(source_key[4:]).path
    last = path.rstrip("/").rsplit("/", 1)[-1]
    return [c for c in last.split("+") if _CAT.match(c)]


def split_announce(summary: str) -> tuple[str, str, str]:
    """RSS の description の先頭 "arXiv:ID Announce Type: new Abstract: " を分ける。(ID の版つき, 種類, 要旨)。先頭が無ければ ("", "new", 元の文)。"""
    m = _ANNOUNCE.match(summary or "")
    if not m:
        return "", "new", str(summary or "")
    return m.group(1), m.group(2).lower(), summary[m.end():]


def is_replace(item: dict) -> bool:
    return str(item.get("announce") or "").startswith("replace")


def norm_id(value: str) -> str:
    from qnapnewshub import docstore

    return docstore.norm_arxiv(value)


def id_of_item(item: dict) -> str:
    """RSS の記事から arXiv ID（版なし・小文字）。URL か guid（oai:arXiv.org:ID）から。読めなければ空。"""
    for cand in (item.get("url", ""), item.get("guid", "")):
        m = re.search(r"(?:arxiv\.org/abs/|oai:arXiv\.org:)([^\s?#]+)", str(cand), re.I)
        found = norm_id(m.group(1)) if m else ""
        if found:
            return found
    return ""


def version_of(item: dict) -> str:
    """guid（oai:arXiv.org:2501.01234v2）の版（v2）。無ければ空。"""
    m = re.search(r"(v\d+)$", str(item.get("guid") or ""), re.I)
    return m.group(1).lower() if m else ""


def find_ids(*texts: str) -> list[str]:
    """文の中の arXiv ID（URL か "arXiv:ID"）を、出てきた順・重複なしで。規則は docstore.norm_arxiv（旧形式も）。新形式は月が 01〜12 のものだけ。"""
    out: dict[str, None] = {}
    for text in texts:
        for m in _MENTION.finditer(text or ""):
            raw = m.group(1)
            if "/" not in raw and not 1 <= int(raw[2:4]) <= 12:      # 2513.00001 のような月の合わないものは ID ではない
                continue
            found = norm_id(raw)
            if found:
                out[found] = None
    return list(out)


# ---- A: RSS の記事の整理（ID で 1 件・replace は更新だけ） ----

def merge_feed_items(items: list[dict], *, exists=None) -> tuple[list[dict], list[dict], dict]:
    """取った記事（全取得先ぶん）から arXiv の RSS の記事だけを整理する。(保存する記事, 論文の文書にする記事, 数)。
    - 同じ arXiv ID は 1 件（分野をまたいで載る）。new・cross を replace より先に取る。
    - replace・replace-cross は、記事か論文の文書がすでにあるときだけ残す（版の更新）。無ければ捨てる（古い論文の改版を新着にしない）。
    exists(urls, ids) -> (記事の URL の集合, 文書のある arXiv ID の集合) は DB を引く関数（既定は DB）。arXiv 以外の記事はそのまま通す。"""
    kept_other = [i for i in items if not is_feed_key(i.get("source_key", ""))]
    arx = [i for i in items if is_feed_key(i.get("source_key", ""))]
    stats = {"feed": len(arx), "same_id": 0, "replace_updated": 0, "replace_skipped": 0, "no_id": 0}
    if not arx:
        return items, [], stats
    by_id: dict[str, dict] = {}
    for item in sorted(arx, key=lambda i: is_replace(i)):      # new・cross が先（同じ ID に replace が重なっても新着として扱う）
        aid = id_of_item(item)
        if not aid:
            stats["no_id"] += 1
            continue
        if aid in by_id:
            stats["same_id"] += 1
            continue
        item["arxiv_id"] = aid
        by_id[aid] = item
    replaces = [i for i in by_id.values() if is_replace(i)]
    have_urls: set[str] = set()
    have_ids: set[str] = set()
    if replaces:
        have_urls, have_ids = (exists or _exists_in_db)([i["url"] for i in replaces], [i["arxiv_id"] for i in replaces])
    kept: list[dict] = []
    papers: list[dict] = []
    for aid, item in by_id.items():
        if is_replace(item):
            if item["url"] in have_urls:
                kept.append(item)
            if aid in have_ids:
                papers.append(item)
            if item["url"] in have_urls or aid in have_ids:
                stats["replace_updated"] += 1
            else:
                stats["replace_skipped"] += 1
            continue
        kept.append(item)
        papers.append(item)
    return kept_other + kept, papers, stats


def _exists_in_db(urls: list[str], ids: list[str]) -> tuple[set[str], set[str]]:
    from sqlalchemy import select

    from qnapnewshub import db as news_db
    from qnapnewshub.db import Document, DocumentAlias, NewsItem

    have_urls: set[str] = set()
    have_ids: set[str] = set()
    with news_db.session() as db:
        for i in range(0, len(urls), 400):
            have_urls.update(db.scalars(select(NewsItem.url).where(NewsItem.url.in_(urls[i:i + 400]))))
        idents = [f"arxiv:{a}" for a in ids]
        for i in range(0, len(idents), 400):
            part = idents[i:i + 400]
            have_ids.update(x[6:] for x in db.scalars(select(Document.ident).where(Document.ident.in_(part))))
            have_ids.update(x[6:] for x in db.scalars(select(DocumentAlias.ident).where(DocumentAlias.ident.in_(part))))
    return have_urls, have_ids


# ---- B・C: 公式 API の応答（Atom）の読み ----

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_atom(raw: bytes) -> list[dict]:
    """export.arxiv.org/api/query の Atom を読む。DTD・実体の宣言を含む応答は断る。1 件: {id, version, title, summary, published, updated, authors, cats, primary, doi, url}。
    id が読めない項目（エラーの項目も含む）は捨てる。"""
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in raw[:65536].lower():
        raise ValueError("Atom に DTD・実体の宣言があります")
    root = ET.fromstring(raw)
    out = []
    for entry in (e for e in root if _local(e.tag) == "entry"):
        f: dict = {"authors": [], "cats": []}
        for child in entry:
            tag = _local(child.tag)
            text = (child.text or "").strip()
            if tag == "id" and text:
                f["raw_id"] = text
            elif tag in ("title", "summary", "published", "updated", "doi") and text:
                f[tag] = re.sub(r"\s+", " ", text)
            elif tag == "author":
                name = next(((c.text or "").strip() for c in child if _local(c.tag) == "name"), "")
                if name:
                    f["authors"].append(name)
            elif tag == "category" and child.get("term"):
                f["cats"].append(child.get("term"))
            elif tag == "primary_category" and child.get("term"):
                f["primary"] = child.get("term")
        m = re.search(r"arxiv\.org/abs/([^\s?#]+)", f.get("raw_id", ""), re.I)
        aid = norm_id(re.sub(r"v\d+$", "", m.group(1))) if m else ""
        if not aid or not f.get("title"):
            continue
        vm = re.search(r"(v\d+)$", m.group(1), re.I)
        out.append({"id": aid, "version": vm.group(1).lower() if vm else "", "title": f["title"], "summary": f.get("summary", ""), "published": f.get("published"),
                    "updated": f.get("updated"), "authors": f["authors"][:8], "cats": list(dict.fromkeys(f["cats"]))[:8], "primary": f.get("primary", ""),
                    "doi": f.get("doi", ""), "url": f"https://arxiv.org/abs/{aid}"})
    return out


def api_params_for_category(cat: str, *, start: int = 0, per_page: int = 200) -> dict:
    return {"search_query": f"cat:{cat}", "sortBy": "submittedDate", "sortOrder": "descending", "start": start, "max_results": per_page}


def api_params_for_ids(ids: list[str]) -> dict:
    return {"id_list": ",".join(ids), "max_results": len(ids)}


def parse_time(value: str | None) -> datetime | None:
    from qnapnewshub import sources

    return sources.parse_time(value)
